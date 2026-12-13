/* 23G90: the left-of-home list discards every icon when the page leaves
 * the viewport, even during one uninterrupted drag. Keep the last screen
 * of cells in SpringBoard's own prefetch set for a short reversal. */
@protocol DodgeTodayList <NSObject>
- (NSInteger)cellVisibility;
- (NSIndexSet *)visibleGridCellIndexes;
- (NSIndexSet *)prefetchedGridCellIndexes;
- (NSArray *)visibleIcons;
- (NSUInteger)iconColumnsForCurrentOrientation;
- (NSUInteger)iconRowsForCurrentOrientation;
- (id)model;
- (BOOL)isEditing;
@end

@protocol DodgeToday <NSObject>
- (NSInteger)location;
- (BOOL)isViewLoaded;
- (BOOL)isEditing;
- (id<DodgeTodayList>)rootIconListView;
- (id)listModel;
- (void)loadViewIfNeeded;
- (NSUInteger)contentVisibility;
@end

typedef void (*TodayAction)(id, SEL);
typedef void (*TodayUpdateAction)(id, SEL, id);
typedef void (*TodayCellAction)(id, SEL, NSInteger, NSIndexSet *, NSIndexSet *);
static char today_key;
static NSMapTable *today_owners;
static id<DodgeTodayList> today_transition;
static id today_departing;
static NSHashTable *launch_list;
static SEL today_grid;
static NSHashTable *launch_stacks;

static bool
home_sidebar(id<DodgeToday> controller)
{
	return ready && [controller location] == 1 && [controller isViewLoaded] && ![controller isEditing];
}

/* Row removal can come from the folder's visibility pass, outside the
 * Today controller's stack. Keep neither the controller nor its list alive. */
static void
remember_today(id<DodgeToday> controller, id<DodgeTodayList> list)
{
	if (!list || !home_sidebar(controller) || [controller rootIconListView] != list) return;
	if (!today_owners) today_owners = [[NSMapTable weakToWeakObjectsMapTable] retain];
	if ([today_owners objectForKey:list] != controller) [today_owners setObject:controller forKey:list];
}

/* The grid retains icon views, but 23G90 also tears down the stack's
 * children on disappearance. Its layout consults forcesVisible only
 * when offscreen. Keep an existing child in that layout if its own
 * Home list is being prefetched. Leave the visibility, pause, editing
 * and host-detach callbacks to SpringBoard. All references here are weak. */
@protocol DodgeWidgetStack <NSObject>
- (UIView *)viewIfLoaded;
- (NSArray *)childViewControllers;
- (NSUInteger)userVisibilityStatus;
- (BOOL)isEditing;
- (id)host;
@end

typedef void (*StackAppearance)(id, SEL, BOOL);
static NSMapTable *today_stacks, *today_children;

static id<DodgeTodayList>
stack_list(id<DodgeWidgetStack> stack)
{
	for (UIView *v = [stack viewIfLoaded]; v; v = v.superview) {
		id<DodgeToday> owner = [today_owners objectForKey:v];
		if (owner && home_sidebar(owner) && [owner rootIconListView] == (id)v)
			return (id<DodgeTodayList>)v;
	}
	return nil;
}

static bool
can_prefetch(id<DodgeTodayList> list, NSIndexSet *cells, NSIndexSet *pending)
{
	return [cells isKindOfClass:[NSIndexSet class]] && cells.count && !pending.count &&
	    (cells.count <= 256 || (cells.count <= 4096 && [list visibleIcons].count <= 24));
}

static void
stack_leaving(id<DodgeWidgetStack> stack, SEL cmd, BOOL animated)
{
	if ([NSThread isMainThread] && today_owners) {
		/* The view can already be detached by the time of the layout. */
		id<DodgeTodayList> list = stack_list(stack);
		if (list) {
			if (!today_stacks) today_stacks = [[NSMapTable weakToWeakObjectsMapTable] retain];
			[today_stacks setObject:list forKey:stack];
			note_once(StackLeaving, "Today stack leaving Home list");
		} else [today_stacks removeObjectForKey:stack];
	}
	((StackAppearance)original[StackLeaving])(stack, cmd, animated);
}

/* R55: viewWillDisappear came before the row-release callback. The
 * disappearing stack can run its final layout with all 36 cells still
 * listed as visible. Allow that one call to bridge to the list ticket.
 * An ordinary query before or after the callback has no early credit. */
static void
stack_hidden(id<DodgeWidgetStack> stack, SEL cmd, BOOL animated)
{
	StackAppearance hidden = (StackAppearance)original[StackHidden];
	if (![NSThread isMainThread] || ![today_stacks objectForKey:stack]) {
		hidden(stack, cmd, animated);
		return;
	}
	id previous = today_departing;
	today_departing = stack;
	@try {
		hidden(stack, cmd, animated);
	} @finally {
		today_departing = previous;
	}
	if ([launch_stacks containsObject:stack]) {
		id child = [stack childViewControllers].firstObject;
		if (child) {
			if (!today_children) today_children = [[NSMapTable weakToWeakObjectsMapTable] retain];
			[today_children setObject:child forKey:stack];
			note_once(LaunchChildReady, "Today hidden stack has child");
		}
	}
	note_once(StackHidden, "Today stack completed disappearance");
}

static BOOL
stack_keep(id<DodgeWidgetStack> stack, SEL cmd)
{
	BOOL preferred = ((BOOL (*)(id, SEL))original[StackKeep])(stack, cmd);
	if (preferred || ![NSThread isMainThread] || !today_owners || !ready) return preferred;
	id<DodgeTodayList> list = [today_stacks objectForKey:stack] ?: stack_list(stack);
	if (!list || [stack isEditing]) return NO;
	id<DodgeToday> owner = [today_owners objectForKey:list];
	if (!owner || !home_sidebar(owner) || [owner rootIconListView] != list) return NO;
	id child = [stack childViewControllers].firstObject;
	NSUInteger status = [stack userVisibilityStatus];
	BOOL hosted = [stack host] != nil;
	NSArray *ticket = objc_getAssociatedObject(list, &today_key);
	NSIndexSet *cells = [list visibleGridCellIndexes], *pending = [list prefetchedGridCellIndexes];
	bool early = today_departing == stack && !ticket && [list cellVisibility] == 1 &&
	    can_prefetch(list, cells, pending);
	static bool sampled;
	if (!sampled) {
		sampled = true;
		char line[116];
		snprintf(line, sizeof(line), "Today stack layout status %lu host %d child %d early %d ticket %d",
		    (unsigned long)status, (int)hosted, child != nil, (int)early, ticket != nil);
		note_once(StackDecision, line);
	}
	/* R57: the disappearing layout still had status 2 (transition)
	 * before the list released its cells. Accept it only inside that
	 * very stack's disappearance, never change its visibility status. */
	bool departing = today_departing == stack && status == 2;
	if (!hosted || (status != 1 && !departing)) return NO;
	if (!early && today_transition != list && (!ticket || [list cellVisibility] != 1 ||
	    cells.count || pending != ticket.firstObject)) return NO;
	if (!child) {
		/* R63 prefetched the icon views, but the first hidden layout
		 * had zero children. Let that layout prepare the active child
		 * while the native widget host still reports hidden status 1. */
		if (status != 1 || ticket.count != 2 || [launch_list anyObject] != list ||
		    cells.count || pending != ticket.firstObject || [launch_stacks containsObject:stack] ||
		    launch_stacks.count >= 8) return NO;
		if (!launch_stacks) launch_stacks = [[NSHashTable weakObjectsHashTable] retain];
		[launch_stacks addObject:stack];
		note_once(LaunchChild, "Today requested hidden stack child");
		return YES;
	}
	if (!today_children) today_children = [[NSMapTable weakToWeakObjectsMapTable] retain];
	[today_children setObject:child forKey:stack];
	note_once(StackKeep, departing ? "Today stack kept for reversal during transition" :
	    "Today stack kept for reversal");
	return YES;
}

static void
stack_returning(id<DodgeWidgetStack> stack, SEL cmd, BOOL animated)
{
	if ([NSThread isMainThread]) {
		id child = [today_children objectForKey:stack];
		if (child && [[stack childViewControllers] indexOfObjectIdenticalTo:child] != NSNotFound)
			note_once(StackReturning, "Today stack reused existing child");
		[today_children removeObjectForKey:stack];
		[today_stacks removeObjectForKey:stack];
		[launch_stacks removeObject:stack];
	}
	((StackAppearance)original[StackReturning])(stack, cmd, animated);
}

static void
today_cleanup(id<DodgeToday> controller, SEL cmd)
{
	TodayAction clean = (TodayAction)original[TodayCleanup];
	/* Location 1 is left of Home. Cover Sheet has a different owner (2).
	 * Never load a view just to optimize its disappearance. */
	if ([NSThread isMainThread] && home_sidebar(controller)) {
		remember_today(controller, [controller rootIconListView]);
		note_once(TodayCleanup, "Today home list cleanup");
	}
	clean(controller, cmd);
}

/* The visible rectangle can become empty before viewDidDisappear.
 * Both paths must see the same previously visible cells. */
static void
today_update(id<DodgeToday> controller, SEL cmd, id<DodgeTodayList> list)
{
	TodayUpdateAction update = (TodayUpdateAction)original[TodayUpdate];
	if ([NSThread isMainThread]) remember_today(controller, list);
	update(controller, cmd, list);
}

@protocol DodgeHomePages <NSObject>
- (BOOL)isVertical;
- (BOOL)isEditing;
- (BOOL)isRotating;
- (NSUInteger)iconPageCount;
- (NSUInteger)contentVisibility;
- (NSInteger)currentPageIndex;
- (NSInteger)firstIconPageIndex;
- (NSArray *)iconListViews;
@end

/* 23G90 uses numberOfInitialPagesToPreferVisible only after intersection
 * with the viewport. Once settled it still calls hideAllIcons on the
 * adjacent list. Keep its allocation in the native non-visible set. */
static NSMapTable *home_grids, *home_roots;

static bool
home_pair_active(id<DodgeHomePages> root)
{
	if (!root || !ready || [root isEditing] || [root isVertical] || [root isRotating] ||
	    [root iconPageCount] < 2) return false;
	NSUInteger state = [root contentVisibility];
	NSInteger page = [root currentPageIndex], first = [root firstIconPageIndex];
	return (state == 0 || state == 3) && first >= 0 && page >= first && page - first < 2;
}

static void
home_grid_update(id<DodgeHomePages> root, SEL cmd, BOOL layout)
{
	typedef void (*Update)(id, SEL, BOOL);
	Update update = (Update)original[HomeGridUpdate];
	if ([NSThread isMainThread] && home_pair_active(root)) {
		NSArray *pages = [root iconListViews];
		if ([pages isKindOfClass:[NSArray class]] && pages.count >= 2) {
			if (!home_roots) home_roots = [[NSMapTable weakToWeakObjectsMapTable] retain];
			for (NSUInteger i = 0; i < 2; i++)
				if ([home_roots objectForKey:pages[i]] != root) [home_roots setObject:root forKey:pages[i]];
		}
	}
	update(root, cmd, layout);
}

static bool
home_grid_cells(id<DodgeTodayList> list, SEL cmd, NSInteger mode, NSIndexSet *visible, NSIndexSet *prefetch)
{
	id<DodgeHomePages> root = [home_roots objectForKey:list];
	if (!home_pair_active(root) || mode < 0 || mode > 2) return false;
	/* The model count can advance before the backing view array. */
	NSArray *pages = [root iconListViews];
	if (![pages isKindOfClass:[NSArray class]] || pages.count < 2 || (pages[0] != list && pages[1] != list) ||
	    [list isEditing] || ![list model]) return false;
	NSUInteger cols = [list iconColumnsForCurrentOrientation], rows = [list iconRowsForCurrentOrientation];
	if (!cols || cols > 12 || !rows || rows > 12 || cols * rows > 72) return false;
	NSUInteger count = cols * rows;
	if ((visible.count && visible.lastIndex >= count) || (prefetch.count && prefetch.lastIndex >= count) ||
	    (mode != 1 && (visible.count || prefetch.count))) return false;
	/* Mode 0 materializes exactly [0, columns * rows), but the change
	 * between 0 and 1 forces layoutIconsNow. Use explicit index sets
	 * for both sides so SpringBoard diffs two identical allocation sets.
	 * Mode 1 with two empty sets is also a native hide request. */
	NSIndexSet *ticket = [home_grids objectForKey:list];
	bool held = ticket && [list cellVisibility] == 1 && [list prefetchedGridCellIndexes] == ticket;
	NSIndexSet *grid = held && ticket.count == count ? ticket :
	    [NSIndexSet indexSetWithIndexesInRange:NSMakeRange(0, count)];
	NSIndexSet *shown = mode == 0 ? grid : visible ?: [NSIndexSet indexSet];
	NSIndexSet *waiting = grid;
	if (shown.count == count) waiting = [NSIndexSet indexSet];
	else if (shown.count) {
		NSMutableIndexSet *rest = [[grid mutableCopy] autorelease];
		[rest removeIndexes:shown];
		waiting = rest;
	}
	if (prefetch.count && ![waiting containsIndexes:prefetch]) return false;
	((TodayCellAction)original[TodayCells])(list, cmd, 1, shown, waiting);
	NSIndexSet *pending = [list prefetchedGridCellIndexes];
	bool accepted = [list cellVisibility] == 1 && [[list visibleGridCellIndexes] isEqualToIndexSet:shown] &&
	    [pending isEqualToIndexSet:waiting];
	if (accepted && !shown.count) {
		if (!home_grids) home_grids = [[NSMapTable weakToStrongObjectsMapTable] retain];
		[home_grids setObject:pending forKey:list];
		note_once(HomeGridHeld, "Home adjacent grid prefetched");
	} else {
		[home_grids removeObjectForKey:list];
		if (accepted && held && shown.count) note_once(HomeGridReused, "Home adjacent grid reactivated");
		if (accepted && mode == 0) note_once(HomeGridUpdate, "Home explicit full grid");
	}
	return true;
}

static void
release_home_grids(void)
{
	[home_roots removeAllObjects];
	for (id<DodgeTodayList> list in [[home_grids keyEnumerator] allObjects]) {
		NSIndexSet *ticket = [home_grids objectForKey:list];
		[home_grids removeObjectForKey:list];
		if (ticket && [list cellVisibility] == 1 && ![list visibleGridCellIndexes].count &&
		    [list prefetchedGridCellIndexes] == ticket)
			((TodayCellAction)original[TodayCells])(list, today_grid, 2, nil, nil);
	}
}

static void
today_cells(id<DodgeTodayList> list, SEL cmd, NSInteger mode, NSIndexSet *visible, NSIndexSet *prefetch)
{
	TodayCellAction apply = (TodayCellAction)original[TodayCells];
	id<DodgeToday> owner = [NSThread isMainThread] ? [today_owners objectForKey:list] : nil;
	if (!owner && [NSThread isMainThread] && home_roots &&
	    home_grid_cells(list, cmd, mode, visible, prefetch)) return;
	if (!owner || !home_sidebar(owner) || [owner rootIconListView] != list) {
		apply(list, cmd, mode, visible, prefetch);
		return;
	}
	/* Mode 0 shows all cells. Mode 1 takes two sets and folds to mode 2
	 * (remove all) when both are empty. Never replace native prefetches. */
	NSArray *ticket = objc_getAssociatedObject(list, &today_key);
	if ((mode != 1 && mode != 2) || visible.count || prefetch.count) {
		if (ticket) {
			bool reuse = visible.count && [list prefetchedGridCellIndexes] == ticket.firstObject &&
			    [[list prefetchedGridCellIndexes] containsIndex:visible.firstIndex];
			if ([launch_list anyObject] == list) {
				[launch_list removeAllObjects];
				if (reuse) note_once(HomeReused, "Today launch rows reactivated");
			}
			objc_setAssociatedObject(list, &today_key, nil, OBJC_ASSOCIATION_ASSIGN);
			if (reuse) note_once(TodayReused, "Today rows reactivated");
		}
		apply(list, cmd, mode, visible, prefetch);
		return;
	}
	NSIndexSet *cells = [list visibleGridCellIndexes];
	NSIndexSet *pending = [list prefetchedGridCellIndexes];
	static bool counted;
	if (!counted && (cells.count || pending.count)) {
		counted = true;
		char line[96];
		snprintf(line, sizeof(line), "Today release mode %ld old %ld visible %lu pending %lu",
		    (long)mode, (long)[list cellVisibility], (unsigned long)cells.count, (unsigned long)pending.count);
		note_once(TodayUpdate, line);
	}
	if (ticket && !cells.count && pending == ticket.firstObject && [list cellVisibility] == 1) {
		/* The later cleanup is the same disappearance. Don't extend it. */
		apply(list, cmd, 1, [NSIndexSet indexSet], pending);
		return;
	}
	if (!can_prefetch(list, cells, pending)) {
		apply(list, cmd, mode, visible, prefetch);
		return;
	}
	/* Keep the *visible* set empty. 23G90 diffs the union for allocation
	 * and uses visible cells alone for widget content visibility. */
	id<DodgeTodayList> previous = today_transition;
	today_transition = list;
	@try {
		apply(list, cmd, 1, [NSIndexSet indexSet], cells);
	} @finally {
		today_transition = previous;
	}
	NSIndexSet *held = [list prefetchedGridCellIndexes];
	if (!held.count || [list visibleGridCellIndexes].count || ![held isEqualToIndexSet:cells]) return;
	ticket = @[held];
	objc_setAssociatedObject(list, &today_key, ticket, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
	note_once(TodayCells, "Today cells prefetched");
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 1400 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
		if (objc_getAssociatedObject(list, &today_key) != ticket) return;
		objc_setAssociatedObject(list, &today_key, nil, OBJC_ASSOCIATION_ASSIGN);
		if ([list cellVisibility] == 1 && ![list visibleGridCellIndexes].count &&
		    held.count && [list prefetchedGridCellIndexes] == held) {
			apply(list, cmd, 2, nil, nil);
			note_once(TodayExpired, "Today prefetch retired");
		}
	});
}

@protocol DodgeHomeManager <NSObject>
- (id)rootFolderController;
- (id<DodgeToday>)leadingTodayViewController;
- (BOOL)isEditing;
- (BOOL)isRootFolderContentVisible;
- (BOOL)isRootFolderScrolling;
- (BOOL)isShowingOrTransitioningToLeadingCustomView;
- (BOOL)isShowingModalInteraction;
@end

/* The first reveal still paid for creating every icon view synchronously.
 * Ask the Home list for one screen of non-visible cells once, after Home
 * settles. No presentation or appearance callbacks and no Cover Sheet. */
static unsigned home_generation;
static bool launch_attempted;

static void
release_launch_rows(void)
{
	id<DodgeTodayList> list = [launch_list anyObject];
	if (!list) return;
	[launch_list removeAllObjects];
	NSArray *ticket = objc_getAssociatedObject(list, &today_key);
	if (ticket.count != 2) return;
	bool ours = [list cellVisibility] == 1 && ![list visibleGridCellIndexes].count &&
	    [list prefetchedGridCellIndexes] == ticket.firstObject;
	objc_setAssociatedObject(list, &today_key, nil, OBJC_ASSOCIATION_ASSIGN);
	if (ours) {
		((TodayCellAction)original[TodayCells])(list, today_grid, 2, nil, nil);
		note_once(HomeLeaving, "Today launch rows retired");
	}
}

static void
prime_home(id<DodgeHomeManager> manager, id root)
{
	if (launch_attempted || !ready || [manager rootFolderController] != root) return;
	if (![manager isRootFolderContentVisible] || [manager isEditing] || [manager isRootFolderScrolling] ||
	    [manager isShowingOrTransitioningToLeadingCustomView] || [manager isShowingModalInteraction]) {
		note_once(HomeSkipped, "Today launch skipped busy Home");
		return;
	}
	id<DodgeToday> today = [manager leadingTodayViewController];
	if (![today isKindOfClass:objc_lookUpClass("SBHTodayViewController")] ||
	    [today location] != 1 || [today isEditing] || ![today listModel]) {
		note_once(HomeSkipped, "Today launch skipped missing Home list");
		return;
	}
	launch_attempted = true;
	[today loadViewIfNeeded];
	id<DodgeTodayList> list = [today rootIconListView];
	if (!home_sidebar(today) || ![list isKindOfClass:objc_lookUpClass("SBIconListView")] ||
	    [today listModel] != [list model] || [list isEditing]) {
		note_once(HomeSkipped, "Today launch skipped list mismatch");
		return;
	}
	remember_today(today, list);
	NSUInteger state = [today contentVisibility];
	NSUInteger columns = [list iconColumnsForCurrentOrientation], rows = [list iconRowsForCurrentOrientation];
	if ((state != 1 && state != 2) || [list cellVisibility] != 2 || [list visibleGridCellIndexes].count ||
	    [list prefetchedGridCellIndexes].count || objc_getAssociatedObject(list, &today_key) ||
	    columns < 1 || columns > 12 || !rows) {
		char line[100];
		snprintf(line, sizeof(line), "Today launch skip state %lu mode %ld grid %lux%lu",
		    (unsigned long)state, (long)[list cellVisibility], (unsigned long)columns, (unsigned long)rows);
		note_once(HomeSkipped, line);
		return;
	}
	/* Previously observed 36 visible cells on this 360 x 792 pt display.
	 * Bound rows before multiplication; some list layouts are unbounded. */
	NSUInteger count = columns * MIN(rows, 36u / columns);
	NSIndexSet *screen = [NSIndexSet indexSetWithIndexesInRange:NSMakeRange(0, count)];
	((TodayCellAction)original[TodayCells])(list, today_grid, 1, [NSIndexSet indexSet], screen);
	NSIndexSet *held = [list prefetchedGridCellIndexes];
	if ([list cellVisibility] != 1 || [list visibleGridCellIndexes].count || ![held isEqualToIndexSet:screen]) return;
	objc_setAssociatedObject(list, &today_key, @[held, @"launch"], OBJC_ASSOCIATION_RETAIN_NONATOMIC);
	launch_list = [[NSHashTable weakObjectsHashTable] retain];
	[launch_list addObject:list];
	char line[96];
	snprintf(line, sizeof(line), "Today launch prefetched %lu cells", (unsigned long)count);
	note_once(HomePrefetch, line);
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 60LL * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
		release_launch_rows();
	});
}

static void
home_entering(id<DodgeHomeManager> manager, SEL cmd, id root)
{
	((TodayUpdateAction)original[HomeEntering])(manager, cmd, root);
	if (![NSThread isMainThread] || launch_attempted || !root || [manager rootFolderController] != root) return;
	unsigned generation = ++home_generation;
	note_once(HomeEntering, "Today launch scheduled");
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 3LL * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
		if (generation != home_generation) return;
		if (ready) prime_home(manager, root);
		else dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 5LL * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
			if (generation == home_generation) prime_home(manager, root);
		});
	});
}

static void
home_leaving(id<DodgeHomeManager> manager, SEL cmd, id root)
{
	((TodayUpdateAction)original[HomeLeaving])(manager, cmd, root);
	if ([NSThread isMainThread] && [manager rootFolderController] == root) {
		home_generation++;
		release_launch_rows();
		release_home_grids();
	}
}

static bool
today_method(Class cls, SEL sel, const char *encoding)
{
	Method method = class_getInstanceMethod(cls, sel);
	const char *type = method ? method_getTypeEncoding(method) : NULL;
	return type && !strcmp(type, encoding);
}

/* Let the native root folder retain the first two icon grids. Its own
 * contentVisibility and page type checks still decide what can be shown.
 * Do not apply this preference to folders, Today or the App Library. */
static NSUInteger
home_pages(id<DodgeHomePages> folder, SEL cmd)
{
	NSUInteger preferred = ((NSUInteger (*)(id, SEL))original[HomePages])(folder, cmd);
	if (preferred >= 2 || ![NSThread isMainThread] || !ready || [folder isVertical] ||
	    [folder isEditing] || [folder iconPageCount] < 2) return preferred;
	note_once(HomePages, "Home keeps two icon grids");
	return 2;
}

static void
install_today(void)
{
	if (!original[HomePages]) {
		Class root = objc_lookUpClass("SBRootFolderView");
		if (root && today_method(root, @selector(isVertical), "B16@0:8") &&
		    today_method(root, @selector(isEditing), "B16@0:8") &&
		    today_method(root, @selector(iconPageCount), "Q16@0:8"))
			install(HomePages, "SBRootFolderView", false, "numberOfInitialPagesToPreferVisible",
			    "Q16@0:8", (IMP)home_pages);
	}
	if (!original[StackKeep]) {
		Class stack = objc_lookUpClass("SBHWidgetStackViewController");
		if (stack && today_method(stack, @selector(viewIfLoaded), "@16@0:8") &&
		    today_method(stack, @selector(childViewControllers), "@16@0:8") &&
		    today_method(stack, @selector(userVisibilityStatus), "Q16@0:8") &&
		    today_method(stack, @selector(isEditing), "B16@0:8") &&
		    today_method(stack, @selector(host), "@16@0:8") &&
		    today_method(stack, sel_registerName("_updateWidgetViewsWithAnimationUpdateMode:"), "v24@0:8q16")) {
			install(StackLeaving, "SBHWidgetStackViewController", false, "viewWillDisappear:",
			    "v20@0:8B16", (IMP)stack_leaving);
			install(StackHidden, "SBHWidgetStackViewController", false, "viewDidDisappear:",
			    "v20@0:8B16", (IMP)stack_hidden);
			install(StackReturning, "SBHWidgetStackViewController", false, "viewWillAppear:",
			    "v20@0:8B16", (IMP)stack_returning);
			if (original[StackLeaving] && original[StackHidden] && original[StackReturning])
				install(StackKeep, "SBHWidgetStackViewController", false, "forcesVisible",
				    "B16@0:8", (IMP)stack_keep);
		}
	}
	if (original[TodayCleanup] && original[TodayUpdate]) return;
	Class today = objc_lookUpClass("SBHTodayViewController"), list = objc_lookUpClass("SBIconListView");
	if (!today || !list || !today_method(today, @selector(location), "q16@0:8") ||
	    !today_method(today, @selector(rootIconListView), "@16@0:8") ||
	    !today_method(today, @selector(isViewLoaded), "B16@0:8") ||
	    !today_method(today, @selector(isEditing), "B16@0:8") ||
	    !today_method(list, @selector(cellVisibility), "q16@0:8") ||
	    !today_method(list, @selector(visibleIcons), "@16@0:8") ||
	    !today_method(list, @selector(visibleGridCellIndexes), "@16@0:8") ||
	    !today_method(list, @selector(prefetchedGridCellIndexes), "@16@0:8")) return;
	install(TodayCells, "SBIconListView", false, "setCellVisibility:visibleGridCellIndexes:prefetchedGridCellIndexes:",
	    "v40@0:8q16@24@32", (IMP)today_cells);
	if (!original[TodayCells]) return;
	install(TodayCleanup, "SBHTodayViewController", false, "cleanupViews", "v16@0:8", (IMP)today_cleanup);
	install(TodayUpdate, "SBHTodayViewController", false, "_updateVisibleRowRangeForListView:",
	    "v24@0:8@16", (IMP)today_update);
	Class manager = objc_lookUpClass("SBHIconManager");
	if (!manager || !today_method(manager, @selector(rootFolderController), "@16@0:8") ||
	    !today_method(manager, @selector(leadingTodayViewController), "@16@0:8") ||
	    !today_method(manager, @selector(isRootFolderContentVisible), "B16@0:8") ||
	    !today_method(manager, @selector(isRootFolderScrolling), "B16@0:8") ||
	    !today_method(manager, @selector(isShowingOrTransitioningToLeadingCustomView), "B16@0:8") ||
	    !today_method(manager, @selector(isShowingModalInteraction), "B16@0:8") ||
	    !today_method(manager, @selector(isEditing), "B16@0:8") ||
	    !today_method(today, @selector(loadViewIfNeeded), "v16@0:8") ||
	    !today_method(today, @selector(contentVisibility), "Q16@0:8") ||
	    !today_method(today, @selector(listModel), "@16@0:8") ||
	    !today_method(list, @selector(model), "@16@0:8") ||
	    !today_method(list, @selector(isEditing), "B16@0:8") ||
	    !today_method(list, @selector(iconColumnsForCurrentOrientation), "Q16@0:8") ||
	    !today_method(list, @selector(iconRowsForCurrentOrientation), "Q16@0:8")) return;
	today_grid = sel_registerName("setCellVisibility:visibleGridCellIndexes:prefetchedGridCellIndexes:");
	install(HomeLeaving, "SBHIconManager", false, "rootFolderControllerViewDidDisappear:",
	    "v24@0:8@16", (IMP)home_leaving);
	if (original[HomeLeaving])
		install(HomeEntering, "SBHIconManager", false, "rootFolderControllerViewWillAppear:",
		    "v24@0:8@16", (IMP)home_entering);
	Class root = objc_lookUpClass("SBRootFolderView");
	if (original[HomePages] && original[HomeLeaving] && today_method(root, @selector(isRotating), "B16@0:8") &&
	    today_method(root, @selector(contentVisibility), "Q16@0:8") &&
	    today_method(root, @selector(firstIconPageIndex), "q16@0:8") &&
	    today_method(root, @selector(currentPageIndex), "q16@0:8") &&
	    today_method(root, @selector(iconListViews), "@16@0:8"))
		install(HomeGridUpdate, "SBRootFolderView", false, "updateIconListIndexAndVisibility:",
		    "v20@0:8B16", (IMP)home_grid_update);
}
