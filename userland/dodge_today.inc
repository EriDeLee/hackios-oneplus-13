/* 23G90: the left-of-home list discards every icon when the page leaves
 * the viewport, even during one uninterrupted drag. Keep the last screen
 * of cells in SpringBoard's own prefetch set for a short reversal. */
@protocol DodgeControlIcon <NSObject>
- (NSUInteger)userVisibilityStatus;
- (void)setUserVisibilityStatus:(NSUInteger)status;
- (id)customIconImageViewController;
@end

@protocol DodgeTodayList <NSObject>
- (NSInteger)cellVisibility;
- (NSIndexSet *)visibleGridCellIndexes;
- (NSIndexSet *)prefetchedGridCellIndexes;
- (NSArray *)visibleIcons;
- (NSUInteger)iconColumnsForCurrentOrientation;
- (NSUInteger)iconRowsForCurrentOrientation;
- (NSUInteger)numberOfDisplayedIconViews;
- (NSUInteger)contentVisibility;
- (id<DodgeControlIcon>)displayedIconViewForIcon:(id)icon;
- (NSUInteger)iconViewUserVisibilityStatusForIcon:(id)icon;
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
static NSMapTable *home_grids, *home_roots, *home_children;
static bool home_list_active(id<DodgeTodayList> list);
static bool home_sidebar(id<DodgeToday> controller);

/* The run-loop sampler starts at 25 ms. On motion-profile boots only,
 * time shorter synchronous updates on the same clock as the contacts.
 * Nested calls overlap; the records are not additive. */
static void
grid_sample(const char *op, const char *area, double start, long state, long before, long after)
{
	static unsigned samples;
	double end = CACurrentMediaTime();
	if (samples >= 512 || end >= 1200 || (end - start < .0004 && before == after)) return;
	samples++;
	char line[144];
	snprintf(line, sizeof(line), "dodge: grid %s %s at %.0f us %.0f state %ld views %ld %ld",
	    area, op, start * 1e6, (end - start) * 1e6, state, before, after);
	sysctlbyname("kern.annibale.say", NULL, NULL, line, strlen(line) + 1);
}

static const char *
grid_area(id list)
{
	if ([home_roots objectForKey:list]) return "home";
	if ([today_owners objectForKey:list]) return "today";
	Class controls = objc_lookUpClass("CCUIIconListView");
	return controls && [list isKindOfClass:controls] ? "control" : NULL;
}

/* Measure the native work synchronously nested in one visibility
 * change. Do not infer it from the next display completion. */
typedef struct {
	double mode, status, pause, batch, scene, flush;
	unsigned calls, transitions, created, flushes;
} WidgetTimes;
static WidgetTimes *widget_times;
static id<DodgeTodayList> batching_list;

static void
profile_widget(unsigned slot, id obj, SEL cmd, NSUInteger value)
{
	WidgetTimes *times = [NSThread isMainThread] ? widget_times : NULL;
	double start = times ? CACurrentMediaTime() : 0;
	if (slot == ProfileMode) ((void (*)(id, SEL, NSInteger))original[slot])(obj, cmd, (NSInteger)value);
	else ((void (*)(id, SEL, NSUInteger))original[slot])(obj, cmd, value);
	if (times) {
		double elapsed = CACurrentMediaTime() - start;
		if (slot == ProfileMode) times->mode += elapsed;
		else if (slot == ProfileStatus) times->status += elapsed;
		else times->pause += elapsed;
	}
}

static void profile_mode(id obj, SEL cmd, NSInteger mode) { profile_widget(ProfileMode, obj, cmd, mode); }
static void profile_status(id obj, SEL cmd, NSUInteger status) { profile_widget(ProfileStatus, obj, cmd, status); }
static void profile_pause(id obj, SEL cmd, NSUInteger reasons) { profile_widget(ProfilePause, obj, cmd, reasons); }

static void
grid_content(id<DodgeTodayList> list, SEL cmd, NSUInteger state)
{
	typedef void (*Content)(id, SEL, NSUInteger);
	Content update = (Content)original[GridContent];
	if (!ready || ![NSThread isMainThread]) {
		update(list, cmd, state);
		return;
	}
	id<DodgeToday> owner = [today_owners objectForKey:list];
	bool scoped = (owner || [home_roots objectForKey:list]) && original[GridEnumeration] &&
	    state <= 3 && [list contentVisibility] != state && ![list isEditing] &&
	    (owner ? home_sidebar(owner) && [owner rootIconListView] == list : home_list_active(list));
	const char *area = profile_grids ? grid_area(list) : NULL;
	if (!area && !scoped) {
		update(list, cmd, state);
		return;
	}
	long count = area ? (long)[list numberOfDisplayedIconViews] : 0;
	WidgetTimes local = {0}, *previous = widget_times;
	id<DodgeTodayList> outer = batching_list;
	double start = area ? CACurrentMediaTime() : 0;
	widget_times = area ? &local : NULL;
	batching_list = scoped ? list : nil;
	@try {
		update(list, cmd, state);
	} @finally {
		batching_list = outer;
		widget_times = previous;
	}
	if (!area) return;
	grid_sample("content", area, start, state, count, [list numberOfDisplayedIconViews]);
	static unsigned reports;
	if (reports < 128 && (local.mode || local.status || local.pause)) {
		reports++;
		char line[210];
		snprintf(line, sizeof(line), "dodge: widgets %s at %.0f state %lu mode %.0f status %.0f pause %.0f batches %u us %.0f "
		    "scene %u/%u/%.0f flush %u/%.0f",
		    area, start * 1e6, (unsigned long)state, local.mode * 1e6, local.status * 1e6, local.pause * 1e6,
		    local.calls, local.batch * 1e6, local.transitions, local.created, local.scene * 1e6,
		    local.flushes, local.flush * 1e6);
		sysctlbyname("kern.annibale.say", NULL, NULL, line, strlen(line) + 1);
	}
}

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
		if ([home_roots objectForKey:v] && home_list_active((id)v)) return (id)v;
	}
	return nil;
}

@protocol DodgeWidgetHost <NSObject>
- (BOOL)_hasScene;
- (void)performBatchUpdate:(void (^)(void))action;
@end

@protocol DodgeWidgetContainer <NSObject>
- (id<DodgeWidgetHost>)_widgetHostViewController;
@end

static void
profile_scene(id<DodgeWidgetHost> host, SEL cmd, BOOL foreground)
{
	WidgetTimes *times = [NSThread isMainThread] ? widget_times : NULL;
	bool missing = times && ![host _hasScene];
	double start = times ? CACurrentMediaTime() : 0;
	((StackAppearance)original[ProfileScene])(host, cmd, foreground);
	if (times) {
		times->scene += CACurrentMediaTime() - start;
		times->transitions++;
		if (missing && [host _hasScene]) times->created++;
	}
}

static void
profile_flush(id host, SEL cmd, id reason)
{
	WidgetTimes *times = [NSThread isMainThread] ? widget_times : NULL;
	double start = times ? CACurrentMediaTime() : 0;
	((TodayUpdateAction)original[ProfileFlush])(host, cmd, reason);
	if (times) {
		times->flush += CACurrentMediaTime() - start;
		times->flushes++;
	}
}

/* 23G90 SBIconListView's visibility block has encoding
 * v32@?0@"SBIconView"8Q16^B24. It synchronously updates content (pause
 * and presentation mode) and then user visibility for this same icon.
 * Chrono's batch applies all settings in order before the block returns
 * to the enumerator. No deferred callbacks, synthetic state or view loads. */
typedef void (^GridVisitor)(id<DodgeControlIcon>, NSUInteger, BOOL *);
typedef void (*GridEnumerationAction)(id, SEL, GridVisitor);

static id<DodgeWidgetContainer>
attached_widget(id<DodgeTodayList> list, id<DodgeControlIcon> icon)
{
	if (![icon isKindOfClass:objc_lookUpClass("SBIconView")]) return nil;
	id<DodgeWidgetStack> stack = [icon customIconImageViewController];
	if (![stack isKindOfClass:objc_lookUpClass("SBHWidgetStackViewController")] ||
	    [stack isEditing] || ![stack host] || stack_list(stack) != list) return nil;
	NSArray *children = [stack childViewControllers];
	if (children.count != 1) return nil;
	id<DodgeWidgetContainer> child = children.firstObject;
	return [child isKindOfClass:objc_lookUpClass("SBHWidgetContainerViewController")] ? child : nil;
}

static void
grid_enumeration(id<DodgeTodayList> list, SEL cmd, GridVisitor visit)
{
	GridEnumerationAction enumerate = (GridEnumerationAction)original[GridEnumeration];
	if (![NSThread isMainThread] || batching_list != list || !visit) {
		enumerate(list, cmd, visit);
		return;
	}
	/* Only the first enumeration inside this setter owns the scope. */
	batching_list = nil;
	enumerate(list, cmd, ^(id<DodgeControlIcon> icon, NSUInteger index, BOOL *stop) {
		id<DodgeWidgetHost> host = [attached_widget(list, icon) _widgetHostViewController];
		if (![host isKindOfClass:objc_lookUpClass("SBHWidgetViewController")] || ![host _hasScene]) {
			visit(icon, index, stop);
			return;
		}
		WidgetTimes *times = widget_times;
		double start = times ? CACurrentMediaTime() : 0;
		[host performBatchUpdate:^{ visit(icon, index, stop); }];
		if (times) {
			times->calls++;
			times->batch += CACurrentMediaTime() - start;
		}
		if ([today_owners objectForKey:list]) note_once(TodayBatch, "Today batched existing widget scene");
		else note_once(HomeBatch, "Home batched existing widget scene");
	});
}

static void
profile_stack(id<DodgeWidgetStack> stack, SEL cmd, NSInteger mode)
{
	id list = [NSThread isMainThread] ? ([today_stacks objectForKey:stack] ?: stack_list(stack)) : nil;
	const char *area = list ? grid_area(list) : NULL;
	long count = area ? (long)[stack childViewControllers].count : 0;
	double start = area ? CACurrentMediaTime() : 0;
	((void (*)(id, SEL, NSInteger))original[ProfileStack])(stack, cmd, mode);
	if (area) grid_sample("stack", area, start, mode, count, [stack childViewControllers].count);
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
	if ([NSThread isMainThread] && (today_owners || home_roots)) {
		/* The view can already be detached by the time of the layout. */
		id<DodgeTodayList> list = stack_list(stack);
		if (list) {
			if (!today_stacks) today_stacks = [[NSMapTable weakToWeakObjectsMapTable] retain];
			[today_stacks setObject:list forKey:stack];
			if ([today_owners objectForKey:list]) note_once(StackLeaving, "Today stack leaving Home list");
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
	id list = [today_stacks objectForKey:stack];
	if (list && [today_owners objectForKey:list])
		note_once(StackHidden, "Today stack completed disappearance");
}

static BOOL
stack_keep(id<DodgeWidgetStack> stack, SEL cmd)
{
	BOOL preferred = ((BOOL (*)(id, SEL))original[StackKeep])(stack, cmd);
	if (preferred || ![NSThread isMainThread] || (!today_owners && !home_roots) || !ready) return preferred;
	id<DodgeTodayList> list = [today_stacks objectForKey:stack] ?: stack_list(stack);
	if (!list || [stack isEditing]) return NO;
	id<DodgeToday> owner = [today_owners objectForKey:list];
	id child = [stack childViewControllers].firstObject;
	NSUInteger status = [stack userVisibilityStatus];
	BOOL hosted = [stack host] != nil;
	if (!owner) {
		/* A Home page can finish disappearing before its cell handoff.
		 * An already attached child may survive that handoff, never a
		 * detached stack from a different list or a new child. */
		if (!child || !hosted || !home_list_active(list) || stack_list(stack) != list ||
		    (status != 1 && !(status == 2 && today_departing == stack))) return NO;
		NSIndexSet *held = [home_grids objectForKey:list];
		if (today_departing != stack && (!held || [list cellVisibility] != 1 ||
		    [list visibleGridCellIndexes].count || [list prefetchedGridCellIndexes] != held)) return NO;
		if (!home_children) home_children = [[NSMapTable weakToWeakObjectsMapTable] retain];
		[home_children setObject:child forKey:stack];
		note_once(HomeStackHeld, "Home retained widget child");
		return YES;
	}
	if (!home_sidebar(owner) || [owner rootIconListView] != list) return NO;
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
		id home_child = [home_children objectForKey:stack];
		if (home_child && [[stack childViewControllers] indexOfObjectIdenticalTo:home_child] != NSNotFound)
			note_once(HomeStackReused, "Home reused widget child");
		[home_children removeObjectForKey:stack];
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
- (BOOL)isScrolling;
- (NSUInteger)iconPageCount;
- (NSUInteger)contentVisibility;
- (NSInteger)currentPageIndex;
- (NSInteger)firstIconPageIndex;
- (id<DodgeToday>)customViewControllerForPageAtIndex:(NSInteger)page;
- (NSArray *)iconListViews;
@end

@protocol DodgeRootController <NSObject>
- (BOOL)isViewLoaded;
- (id<DodgeHomePages>)rootFolderView;
@end

/* 23G90 uses numberOfInitialPagesToPreferVisible only after intersection
 * with the viewport. Once settled it still calls hideAllIcons on the
 * adjacent list. Keep its allocation in the native non-visible set. */
static bool
home_pair_active(id<DodgeHomePages> root)
{
	if (!root || !ready || [root isEditing] || [root isVertical] || [root isRotating] ||
	    [root iconPageCount] < 2) return false;
	NSUInteger state = [root contentVisibility];
	NSInteger page = [root currentPageIndex], first = [root firstIconPageIndex];
	return (state == 0 || state == 3) && first >= 0 && page >= first && page - first < 2;
}

static NSArray *
register_home_pair(id<DodgeHomePages> root)
{
	if (!home_pair_active(root)) return nil;
	NSArray *pages = [root iconListViews];
	Class list = objc_lookUpClass("SBIconListView");
	if (![pages isKindOfClass:[NSArray class]] || pages.count < 2 ||
	    ![pages[0] isKindOfClass:list] || ![pages[1] isKindOfClass:list]) return nil;
	if (!home_roots) home_roots = [[NSMapTable weakToWeakObjectsMapTable] retain];
	for (NSUInteger i = 0; i < 2; i++)
		if ([home_roots objectForKey:pages[i]] != root) [home_roots setObject:root forKey:pages[i]];
	return pages;
}

static void
home_grid_update(id<DodgeHomePages> root, SEL cmd, BOOL layout)
{
	typedef void (*Update)(id, SEL, BOOL);
	Update update = (Update)original[HomeGridUpdate];
	bool main = [NSThread isMainThread];
	double start = profile_grids && main ? CACurrentMediaTime() : 0;
	if (main) register_home_pair(root);
	update(root, cmd, layout);
	if (start) grid_sample("update", "root", start, layout, 0, 0);
}

static bool
home_list_active(id<DodgeTodayList> list)
{
	id<DodgeHomePages> root = [home_roots objectForKey:list];
	if (!home_pair_active(root)) return false;
	/* The model count can advance before the backing view array. */
	NSArray *pages = [root iconListViews];
	return [pages isKindOfClass:[NSArray class]] && pages.count >= 2 &&
	    (pages[0] == list || pages[1] == list) && ![list isEditing] && [list model];
}

/* The current page can already refer to Today when the folder asks
 * to hide the second Home grid. R68 recorded 39 removals of 19 views.
 * R69 also lost the first grid at rest on Today. Bridge existing
 * allocations only, without extending the visible range. */
static bool can_bridge, can_rest;
static bool
resting_on_today(id<DodgeHomePages> root, NSInteger page, NSInteger first)
{
	if (!can_rest || first < 0 || page != first - 1 ||
	    ([root contentVisibility] != 0 && [root contentVisibility] != 3)) return false;
	id<DodgeToday> owner = [root customViewControllerForPageAtIndex:page];
	return [owner isKindOfClass:objc_lookUpClass("SBHTodayViewController")] && home_sidebar(owner);
}

static bool
home_boundary(id<DodgeTodayList> list, NSInteger mode)
{
	id<DodgeHomePages> root = [home_roots objectForKey:list];
	if (!can_bridge || !root || !ready || [root isVertical] || [root isEditing] || [root isRotating] ||
	    [list isEditing] || ![list model] || ![list numberOfDisplayedIconViews]) return false;
	NSArray *pages = [root iconListViews];
	if (![pages isKindOfClass:[NSArray class]] || pages.count < 2 ||
	    (pages[0] != list && pages[1] != list)) return false;
	NSInteger page = [root currentPageIndex], first = [root firstIconPageIndex];
	if (first < 0 || page < first - 1 || page > first) return false;
	if ((pages[0] == list || ![root isScrolling]) && !resting_on_today(root, page, first)) return false;
	if (mode == 2) return [list contentVisibility] == 2;
	NSIndexSet *held = [home_grids objectForKey:list];
	return mode == 0 && held && held == [list prefetchedGridCellIndexes];
}

static bool
home_grid_cells(id<DodgeTodayList> list, SEL cmd, NSInteger mode, NSIndexSet *visible, NSIndexSet *prefetch)
{
	if (mode < 0 || mode > 2) return false;
	bool boundary = !home_list_active(list);
	if (boundary && !home_boundary(list, mode)) return false;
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
		if (boundary && [list numberOfDisplayedIconViews]) {
			id<DodgeHomePages> root = [home_roots objectForKey:list];
			NSArray *pages = [root iconListViews];
			if (pages.firstObject == list) note_once(HomeRest, "Home retained first grid under Today");
			else if (pages.count >= 2 && pages[1] == list)
				note_once(HomeBoundary, "Home held second grid across Today");
		}
	} else {
		[home_grids removeObjectForKey:list];
		if (accepted && held && shown.count) note_once(HomeGridReused, "Home adjacent grid reactivated");
		if (accepted && mode == 0) note_once(HomeGridUpdate, "Home explicit full grid");
	}
	return true;
}

/* Control Center uses SBIconListView with a different, vertical folder.
 * Retain at most three already displayed whole pages during a short
 * round trip. Each hold owns only a native, non-visible set. */
static NSMapTable *control_grids, *control_models;
static bool can_hold_controls;

static bool
control_owns(id<DodgeTodayList> list, NSArray *ticket)
{
	return ticket && [list cellVisibility] == 1 && ![list visibleGridCellIndexes].count &&
	    [list prefetchedGridCellIndexes] == ticket.firstObject;
}

static void
forget_control(id list)
{
	[control_grids removeObjectForKey:list];
	[control_models removeObjectForKey:list];
}

static bool
control_cells(id<DodgeTodayList> list, SEL cmd, NSInteger mode, NSIndexSet *visible, NSIndexSet *prefetch)
{
	NSArray *ticket = [control_grids objectForKey:list];
	if (ticket && (!control_owns(list, ticket) || [control_models objectForKey:list] != [list model] ||
	    [list isEditing] || visible.count || prefetch.count || (mode != 0 && mode != 2))) {
		forget_control(list);
		return false;
	}
	if ((!ticket && mode != 2) || !ready || visible.count || prefetch.count || [list isEditing] ||
	    ![list model]) return false;
	NSUInteger columns = [list iconColumnsForCurrentOrientation], rows = [list iconRowsForCurrentOrientation];
	NSUInteger before = [list numberOfDisplayedIconViews];
	if (profile_grids && before && !ticket) {
		char line[104];
		snprintf(line, sizeof(line), "Control grid %lux%lu mode %ld state %lu visible %lu views %lu",
		    (unsigned long)columns, (unsigned long)rows, (long)[list cellVisibility],
		    (unsigned long)[list contentVisibility], (unsigned long)[list visibleGridCellIndexes].count,
		    (unsigned long)before);
		note_once(ControlShape, line);
	}
	if (!columns || !rows || columns > 12 || rows > 12 || columns * rows > 96 ||
	    !before || before > 32) {
		if (ticket) forget_control(list);
		return false;
	}
	TodayCellAction apply = (TodayCellAction)original[TodayCells];
	if (ticket) {
		NSIndexSet *cells = ticket.firstObject;
		if (cells.count != columns * rows || [ticket[1] unsignedIntegerValue] != columns) {
			forget_control(list);
			return false;
		}
		if (mode == 2) return true;
		forget_control(list);
		apply(list, cmd, 1, cells, [NSIndexSet indexSet]);
		if ([list cellVisibility] != 1 || ![[list visibleGridCellIndexes] isEqualToIndexSet:cells] ||
		    [list prefetchedGridCellIndexes].count) return false;
		/* setContentVisibility: precedes showAllIcons. The cell diff
		 * updates image content, but only the former propagates user
		 * status. Read each status from the now visible native list. */
		for (id icon in [list visibleIcons]) {
			id<DodgeControlIcon> view = [list displayedIconViewForIcon:icon];
			if (![view isKindOfClass:objc_lookUpClass("SBIconView")]) continue;
			NSUInteger state = [list iconViewUserVisibilityStatusForIcon:icon];
			if ([view userVisibilityStatus] != state) [view setUserVisibilityStatus:state];
		}
		if ([list numberOfDisplayedIconViews] == before)
			note_once(ControlReused, "Control page reactivated");
		return true;
	}
	if ([list contentVisibility] != 2 || [list prefetchedGridCellIndexes].count || control_grids.count >= 3)
		return false;
	NSIndexSet *cells = [list visibleGridCellIndexes];
	if (cells.count != columns * rows || cells.lastIndex >= cells.count) return false;
	apply(list, cmd, 1, [NSIndexSet indexSet], cells);
	NSIndexSet *held = [list prefetchedGridCellIndexes];
	if ([list cellVisibility] != 1 || [list visibleGridCellIndexes].count ||
	    ![held isEqualToIndexSet:cells] || before != [list numberOfDisplayedIconViews]) return false;
	if (!control_grids) {
		control_grids = [[NSMapTable weakToStrongObjectsMapTable] retain];
		control_models = [[NSMapTable weakToWeakObjectsMapTable] retain];
	}
	ticket = @[held, @(columns)];
	[control_models setObject:[list model] forKey:list];
	[control_grids setObject:ticket forKey:list];
	note_once(ControlHeld, "Control page prefetched");
	/* Do not capture the list or its controls. A second hide must not
	 * extend this deadline or retire a later hold of the same cells. */
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 3LL * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
		for (id<DodgeTodayList> page in [[control_grids keyEnumerator] allObjects]) {
			if ([control_grids objectForKey:page] != ticket) continue;
			forget_control(page);
			if (control_owns(page, ticket)) {
				apply(page, cmd, 2, nil, nil);
				note_once(ControlExpired, "Control prefetch retired");
			}
			break;
		}
	});
	return true;
}

/* R66 first registered the second grid during the drag. Set up the same
 * explicit partition at idle, only on an already loaded, settled pair. */
static bool can_prime_pair;
static void renew_expired_header(void);

static void
prime_home_pair(id<DodgeRootController> controller, bool returning)
{
	if (!can_prime_pair || !original[HomeGridUpdate] ||
	    ![controller isKindOfClass:objc_lookUpClass("SBRootFolderController")] || ![controller isViewLoaded]) return;
	id<DodgeHomePages> root = [controller rootFolderView];
	if (![root isKindOfClass:objc_lookUpClass("SBRootFolderView")] ||
	    [root currentPageIndex] != [root firstIconPageIndex]) return;
	NSArray *pages = register_home_pair(root);
	if (!pages) return;
	id<DodgeTodayList> first = pages[0], next = pages[1];
	if ([next cellVisibility] != 2 || [next visibleGridCellIndexes].count ||
	    [next prefetchedGridCellIndexes].count || [next numberOfDisplayedIconViews] ||
	    ![first visibleGridCellIndexes].count || !home_list_active(first)) return;
	if ([first cellVisibility] == 0) home_grid_cells(first, today_grid, 0, nil, nil);
	if (home_grid_cells(next, today_grid, 2, nil, nil) && [home_grids objectForKey:next]) {
		char line[100];
		snprintf(line, sizeof(line), "Home primed adjacent page %lu views",
		    (unsigned long)[next numberOfDisplayedIconViews]);
		note_once(HomeGridPrimed, line);
		if (returning && [next numberOfDisplayedIconViews]) {
			note_once(HomeReprimed, "Home restored adjacent grid after occlusion");
			if (renew_header) renew_expired_header();
		}
	}
}

static void
release_home_grids(void)
{
	[home_roots removeAllObjects];
	[home_children removeAllObjects];
	for (id<DodgeTodayList> list in [[home_grids keyEnumerator] allObjects]) {
		NSIndexSet *ticket = [home_grids objectForKey:list];
		[home_grids removeObjectForKey:list];
		if (ticket && [list cellVisibility] == 1 && ![list visibleGridCellIndexes].count &&
		    [list prefetchedGridCellIndexes] == ticket)
			((TodayCellAction)original[TodayCells])(list, today_grid, 2, nil, nil);
	}
}

/* Keep the decision alongside a motion profile's before/after sets. */
enum RowAction { RowOther, RowNative, RowShow, RowRepeat, RowIneligible, RowDeclined, RowHeld };

static enum RowAction
apply_cells(id<DodgeTodayList> list, SEL cmd, NSInteger mode, NSIndexSet *visible, NSIndexSet *prefetch)
{
	TodayCellAction apply = (TodayCellAction)original[TodayCells];
	id<DodgeToday> owner = [NSThread isMainThread] ? [today_owners objectForKey:list] : nil;
	if (!owner && [NSThread isMainThread] && home_roots &&
	    home_grid_cells(list, cmd, mode, visible, prefetch)) return RowOther;
	if (!owner && can_hold_controls && [NSThread isMainThread] &&
	    object_getClass(list) == objc_lookUpClass("CCUIIconListView") &&
	    control_cells(list, cmd, mode, visible, prefetch)) return RowOther;
	if (!owner || !home_sidebar(owner) || [owner rootIconListView] != list) {
		apply(list, cmd, mode, visible, prefetch);
		return RowNative;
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
		return RowShow;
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
		apply(list, cmd, 1, cells ?: [NSIndexSet indexSet], pending);
		return RowRepeat;
	}
	if (!can_prefetch(list, cells, pending)) {
		apply(list, cmd, mode, visible, prefetch);
		return RowIneligible;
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
	if (!held.count || [list visibleGridCellIndexes].count || ![held isEqualToIndexSet:cells]) return RowDeclined;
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
	return RowHeld;
}

/* R105 consumed every slot on the same 7 -> 7 hidden call in 834 ms.
 * Count unchanged calls without printing. Reserve 32 of the 128 lines
 * for actual losses even if the first reversal has many transitions. */
typedef struct { unsigned changes, losses, quiet; } RowBudget;

static bool
row_record(RowBudget *budget, bool changed, bool lost)
{
	if (lost && budget->losses < 32) {
		budget->losses++;
		return true;
	}
	if ((changed || lost) && budget->changes < 96) {
		budget->changes++;
		return true;
	}
	if (budget->quiet != UINT32_MAX) budget->quiet++;
	return false;
}

static unsigned
row_hold(id list, NSIndexSet *pending)
{
	NSArray *ticket = objc_getAssociatedObject(list, &today_key);
	return !ticket ? 0 : pending == ticket.firstObject ? 1 :
	    [pending isEqualToIndexSet:ticket.firstObject] ? 2 : 3;
}

static void
today_cells(id<DodgeTodayList> list, SEL cmd, NSInteger mode, NSIndexSet *visible, NSIndexSet *prefetch)
{
	const char *area = profile_grids && [NSThread isMainThread] ? grid_area(list) : NULL;
	if (!area) {
		apply_cells(list, cmd, mode, visible, prefetch);
		return;
	}
	long count = (long)[list numberOfDisplayedIconViews];
	/* A second disappearance in the same reversal can start with
	 * prefetched rows but no visible rows. Record both partitions and
	 * the hold's identity before a removal, not just expensive setters. */
	static RowBudget budget;
	bool probe = !strcmp(area, "today") && ready && budget.changes + budget.losses < 128;
	long prior = 0;
	NSUInteger shown = 0, waiting = 0;
	unsigned held = 0;
	if (probe) {
		prior = [list cellVisibility];
		shown = [list visibleGridCellIndexes].count;
		NSIndexSet *pending = [list prefetchedGridCellIndexes];
		waiting = pending.count;
		held = row_hold(list, pending);
	}
	double start = CACurrentMediaTime();
	enum RowAction action = apply_cells(list, cmd, mode, visible, prefetch);
	long after = (long)[list numberOfDisplayedIconViews];
	grid_sample("cells", area, start, mode, count, after);
	if (probe && start < 1200) {
		long now = [list cellVisibility];
		NSUInteger current = [list visibleGridCellIndexes].count;
		NSIndexSet *pending = [list prefetchedGridCellIndexes];
		unsigned next = row_hold(list, pending);
		bool changed = prior != now || shown != current || waiting != pending.count ||
		    held != next || count != after || action == RowDeclined;
		if (!row_record(&budget, changed, count > after)) return;
		static const char *const paths[] = {"other", "native", "show", "repeat", "ineligible", "declined", "held"};
		char line[228];
		snprintf(line, sizeof(line), "dodge: rows %.0f request %ld/%lu/%lu prior %ld/%lu/%lu hold %u "
		    "now %ld/%lu/%lu views %ld/%ld path %s next %u quiet %u", start * 1e6, (long)mode,
		    (unsigned long)visible.count, (unsigned long)prefetch.count, prior, (unsigned long)shown,
		    (unsigned long)waiting, held, now, (unsigned long)current, (unsigned long)pending.count,
		    count, after, paths[action], next, budget.quiet);
		budget.quiet = 0;
		sysctlbyname("kern.annibale.say", NULL, NULL, line, strlen(line) + 1);
	}
	if (count && !after && [home_roots objectForKey:list] && can_bridge) {
		id<DodgeHomePages> root = [home_roots objectForKey:list];
		char line[110];
		snprintf(line, sizeof(line), "Home drop %ld page %ld first %ld root %lu list %lu scrolling %d",
		    count, (long)[root currentPageIndex], (long)[root firstIconPageIndex],
		    (unsigned long)[root contentVisibility], (unsigned long)[list contentVisibility], (int)[root isScrolling]);
		note_once(HomeGridDrop, line);
	}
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
static NSHashTable *home_managers;
static unsigned visibility_generation;
static bool today_method(Class cls, SEL sel, const char *encoding);
#include "dodge_switcher.inc"

/* The panel is created hidden before Home. Let its existing tree finish
 * any pending layout during the same one-time idle opportunity as Home.
 * Do not load another panel, attach views or begin presentation. */
@protocol DodgePanel <NSObject>
- (NSUInteger)presentationState;
- (BOOL)isActive;
- (UIView *)viewIfLoaded;
- (UIView *)overlayHeaderView;
@end

static NSHashTable *loaded_panels;
static void schedule_initial_header(void);

static void
control_loaded(id panel, SEL cmd)
{
	((TodayAction)original[ControlLoaded])(panel, cmd);
	if (![NSThread isMainThread] || (launch_attempted && !warm_header)) return;
	if (!loaded_panels) loaded_panels = [[NSHashTable weakObjectsHashTable] retain];
	[loaded_panels addObject:panel];
}

static void
prime_hidden_panel(void)
{
	if (loaded_panels.count != 1) return;
	id<DodgePanel> panel = [loaded_panels anyObject];
	UIView *root = [panel viewIfLoaded];
	if (!root || !root.hidden || [panel isActive] || [panel presentationState] ||
	    root.bounds.size.width != 360 || root.bounds.size.height != 792) return;
	double start = CACurrentMediaTime();
	[root layoutIfNeeded];
	note_once(ControlLayout, "Control hidden layout checked");
	if (profile_grids) grid_sample("hidden", "control", start, 0, 0, 0);
}

/* R73: covering Home with Notification Center retired the adjacent
 * grid. Wait for a settled foreground Home, coalescing short reveals.
 * Only restore the hidden second grid, never replay the Today boot. */
static void
schedule_home_return(void)
{
	unsigned visibility = ++visibility_generation, generation = home_generation;
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 2500 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
		if (visibility != visibility_generation || generation != home_generation || !ready) return;
		id<DodgeHomeManager> manager = [home_managers anyObject];
		if (![manager isRootFolderContentVisible] || [manager isEditing] || [manager isRootFolderScrolling] ||
		    [manager isShowingOrTransitioningToLeadingCustomView] || [manager isShowingModalInteraction]) return;
		id<DodgeRootController> controller = [manager rootFolderController];
		if (![controller isKindOfClass:objc_lookUpClass("SBRootFolderController")] ||
		    ![controller isViewLoaded]) return;
		id<DodgeHomePages> root = [controller rootFolderView];
		if ([root isKindOfClass:objc_lookUpClass("SBRootFolderView")] && [root contentVisibility] == 0 &&
		    ![root isScrolling]) prime_home_pair(controller, true);
	});
}

static void
home_visibility(id<DodgeHomePages> root, SEL cmd, NSUInteger state)
{
	bool observe = [NSThread isMainThread] && ready && launch_attempted && [root contentVisibility] != state;
	((void (*)(id, SEL, NSUInteger))original[HomeVisibility])(root, cmd, state);
	if (!observe) return;
	if (!state && [root contentVisibility] == 0) schedule_home_return();
	else visibility_generation++;
}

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
	prime_home_pair(root, false);
	prime_hidden_panel();
	if (warm_switcher) schedule_switcher_cache();
	if (warm_header) schedule_initial_header();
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
	if (![NSThread isMainThread] || !root || [manager rootFolderController] != root) return;
	if (original[HomeVisibility]) {
		if (!home_managers) home_managers = [[NSHashTable weakObjectsHashTable] retain];
		[home_managers removeAllObjects];
		[home_managers addObject:manager];
		if (launch_attempted) schedule_home_return();
	}
	if (launch_attempted) return;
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
		[home_managers removeAllObjects];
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

/* Only on the bounded motion profile. Activation walks the folder's
 * displayed views. Count the callbacks that reach a prefetched page. */
typedef struct { unsigned count, hidden; double total, held; } ModuleTimes;
static ModuleTimes *module_times;

static void
profile_module(UIViewController *module, SEL cmd)
{
	ModuleTimes *times = [NSThread isMainThread] ? module_times : NULL;
	bool held = false;
	if (times) {
		for (UIView *v = module.viewIfLoaded; v; v = v.superview) {
			NSArray *ticket = [control_grids objectForKey:v];
			if (ticket && control_owns((id)v, ticket)) { held = true; break; }
		}
	}
	double start = times ? CACurrentMediaTime() : 0;
	((TodayAction)original[ProfileModule])(module, cmd);
	if (times) {
		double elapsed = CACurrentMediaTime() - start;
		times->count++;
		times->total += elapsed;
		if (held) { times->hidden++; times->held += elapsed; }
	}
}

static void
profile_pages(id pages, SEL cmd)
{
	TodayAction activate = (TodayAction)original[ProfilePages];
	static unsigned reports;
	if (![NSThread isMainThread] || reports >= 64) {
		activate(pages, cmd);
		return;
	}
	reports++;
	ModuleTimes local = {0}, *previous = module_times;
	double start = CACurrentMediaTime();
	module_times = &local;
	@try {
		activate(pages, cmd);
	} @finally {
		module_times = previous;
	}
	char line[144];
	snprintf(line, sizeof(line), "dodge: modules at %.0f us %.0f calls %u cost %.0f held %u cost %.0f",
	    start * 1e6, (CACurrentMediaTime() - start) * 1e6, local.count, local.total * 1e6,
	    local.hidden, local.held * 1e6);
	sysctlbyname("kern.annibale.say", NULL, NULL, line, strlen(line) + 1);
}

#include "dodge_panel_times.inc"
#include "dodge_control_bar.inc"
#include "dodge_clock.inc"

static id
profile_panel(id panel, SEL cmd, BOOL animated, BOOL interactive)
{
	typedef id (*Begin)(id, SEL, BOOL, BOOL);
	Begin begin = (Begin)original[ProfilePanel];
	if (![NSThread isMainThread]) return begin(panel, cmd, animated, interactive);
	double start = CACurrentMediaTime();
	id result;
	PanelTimes local = {0}, *previous = panel_times;
	panel_times = &local;
	@try {
		result = begin(panel, cmd, animated, interactive);
	} @finally {
		panel_times = previous;
	}
	grid_sample("begin", "control", start, interactive, 0, 0);
	if (interactive && !previous) report_panel(&local, start);
	return result;
}

static void
profile_animation(id runner, SEL cmd, id batch, id done)
{
	double start = [NSThread isMainThread] && panel_times ? CACurrentMediaTime() : 0;
	((void (*)(id, SEL, id, id))original[ProfileAnimation])(runner, cmd, batch, done);
	if (start) grid_sample("animation", "control", start, 0, 0, 0);
}

static void
profile_panel_state(id panel, SEL cmd, NSUInteger state)
{
	double start = [NSThread isMainThread] && panel_times ? CACurrentMediaTime() : 0;
	((void (*)(id, SEL, NSUInteger))original[ProfilePanelState])(panel, cmd, state);
	if (start) grid_sample("state", "control", start, state, 0, 0);
}

static void
profile_active(id panel, SEL cmd)
{
	double start = [NSThread isMainThread] ? CACurrentMediaTime() : 0;
	((TodayAction)original[ProfileActive])(panel, cmd);
	if (start) grid_sample("active", "control", start, 0, 0, 0);
}

static void
profile_cover_setup(id manager, SEL cmd)
{
	double start = [NSThread isMainThread] ? CACurrentMediaTime() : 0;
	((TodayAction)original[ProfileCoverSetup])(manager, cmd);
	if (start) grid_sample("setup", "cover", start, 0, 0, 0);
}

static void
profile_appearance(id controller, SEL cmd, BOOL animated)
{
	StackAppearance appear = (StackAppearance)original[ProfileAppearance];
	if (![NSThread isMainThread]) {
		appear(controller, cmd, animated);
		return;
	}
	PanelTimes local = {.cover = true}, *previous = panel_times;
	double start = CACurrentMediaTime();
	panel_times = &local;
	@try {
		appear(controller, cmd, animated);
	} @finally {
		panel_times = previous;
	}
	grid_sample("appearance", "cover", start, animated, 0, 0);
	if (!previous) report_panel(&local, start);
}

static void
profile_gesture(id controller, SEL cmd)
{
	double start = [NSThread isMainThread] ? CACurrentMediaTime() : 0;
	((TodayAction)original[ProfileGesture])(controller, cmd);
	if (start) grid_sample("gesture", "cover", start, 0, 0, 0);
}

static id
profile_overlay(id overlay, SEL cmd)
{
	double start = [NSThread isMainThread] ? CACurrentMediaTime() : 0;
	id result = ((id (*)(id, SEL))original[ProfileOverlay])(overlay, cmd);
	if (start) grid_sample("overlay", "control", start, 0, 0, 0);
	return result;
}

static void
profile_host(id host, SEL cmd)
{
	double start = [NSThread isMainThread] ? CACurrentMediaTime() : 0;
	((TodayAction)original[ProfileHost])(host, cmd);
	if (start) grid_sample("host", "control", start, 0, 0, 0);
}

static void
profile_cover(id manager, SEL cmd, BOOL gesture)
{
	StackAppearance prepare = (StackAppearance)original[ProfileCover];
	if (!pthread_main_np()) {
		prepare(manager, cmd, gesture);
		return;
	}
	double start = profile_grids ? CACurrentMediaTime() : 0;
	DateProbe *outer = date_probe;
	DateProbe local = {0};
	if (gesture && !outer && ready && original[DateTemplateLookup]) {
		local.pull = ++date_pull;
		date_probe = &local;
	} else date_probe = NULL;
	@try {
		prepare(manager, cmd, gesture);
	} @finally {
		date_probe = outer;
	}
	if (start) grid_sample("prepare", "cover", start, gesture, 0, 0);
	if (start && local.pull) report_date(&local, start);
	if (local.reused) note_once(DateUsed, "Cover date pattern reused");
	if (local.lunar_hits) note_once(AlternateUsed, "Cover lunar formatter reused");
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
	if (warm_switcher || profile_grids) install_switcher_cache();
	if (reuse_date || profile_grids) {
		install(ProfileCover, "SBCoverSheetPresentationManager", false, "_prepareForPresentationTransitionForUserGesture:",
		    "v20@0:8B16", (IMP)profile_cover);
		install_date_patterns();
	}
	install_control_bar();
	if (!original[ControlLoaded]) {
		Class panel = objc_lookUpClass("CCUIMainViewController");
		if (panel && today_method(panel, @selector(presentationState), "Q16@0:8") &&
		    today_method(panel, @selector(isActive), "B16@0:8") &&
		    today_method(panel, @selector(viewIfLoaded), "@16@0:8"))
			install(ControlLoaded, "CCUIMainViewController", false, "viewDidLoad", "v16@0:8", (IMP)control_loaded);
	}
	if (profile_grids) {
		if (today_method(objc_lookUpClass("CHUISWidgetHostViewController"), @selector(_hasScene), "B16@0:8"))
			install(ProfileScene, "CHUISWidgetHostViewController", false, "_updateSceneToForeground:",
			    "v20@0:8B16", (IMP)profile_scene);
		install(ProfileFlush, "CHUISWidgetHostViewController", false, "_flushBatchUpdatesIfNecessaryForReason:",
		    "v24@0:8@16", (IMP)profile_flush);
		install_panel_times();
		install(ProfilePanel, "CCUIMainViewController", false, "_beginPresentationAnimated:interactive:",
		    "@24@0:8B16B20", (IMP)profile_panel);
		install(ProfileActive, "CCUIMainViewController", false, "_becomeActive", "v16@0:8", (IMP)profile_active);
		install(ProfilePanelState, "CCUIMainViewController", false, "setPresentationState:",
		    "v24@0:8Q16", (IMP)profile_panel_state);
		install(ProfileAnimation, "CCUIAnimationRunner", false, "runAnimationBatch:withCompletionBlock:",
		    "v32@0:8@16@?24", (IMP)profile_animation);
		install(ProfileCoverSetup, "SBCoverSheetPresentationManager", false, "_prepareForATransition",
		    "v16@0:8", (IMP)profile_cover_setup);
		install(ProfileAppearance, "CSCoverSheetViewController", false, "viewWillAppear:",
		    "v20@0:8B16", (IMP)profile_appearance);
		install(ProfileGesture, "CSCoverSheetViewController", false, "noteWillPresentForUserGesture",
		    "v16@0:8", (IMP)profile_gesture);
		install(ProfileOverlay, "CCUIOverlayStatusBarPresentationProvider", false, "prepareForPresentation",
		    "@16@0:8", (IMP)profile_overlay);
		install(ProfilePages, "CCUIPagingViewController", false, "willBecomeActive", "v16@0:8", (IMP)profile_pages);
		Class module = objc_lookUpClass("CCUIContentModuleContainerViewController");
		if (!original[ProfileModule] && module && today_method(module, @selector(viewIfLoaded), "@16@0:8"))
			install(ProfileModule, "CCUIContentModuleContainerViewController", false, "willBecomeActive",
			    "v16@0:8", (IMP)profile_module);
		install(ProfileHost, "SBControlCenterController", false, "_willPresent", "v16@0:8", (IMP)profile_host);
	}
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
	Class controller = objc_lookUpClass("SBRootFolderController");
	bool view_count = today_method(list, @selector(numberOfDisplayedIconViews), "Q16@0:8");
	bool inspect_list = view_count && today_method(list, @selector(contentVisibility), "Q16@0:8");
	can_bridge = inspect_list && today_method(root, @selector(isScrolling), "B16@0:8");
	can_rest = can_bridge && today_method(root, @selector(customViewControllerForPageAtIndex:), "@24@0:8q16");
	Class icon = objc_lookUpClass("SBIconView");
	can_hold_controls = inspect_list && icon &&
	    today_method(list, @selector(displayedIconViewForIcon:), "@24@0:8@16") &&
	    today_method(list, @selector(iconViewUserVisibilityStatusForIcon:), "Q24@0:8@16") &&
	    today_method(icon, @selector(userVisibilityStatus), "Q16@0:8") &&
	    today_method(icon, @selector(setUserVisibilityStatus:), "v24@0:8Q16");
	can_prime_pair = view_count && controller && today_method(controller, @selector(rootFolderView), "@16@0:8") &&
	    today_method(controller, @selector(isViewLoaded), "B16@0:8");
	if (!view_count) profile_grids = false;
	Class child = objc_lookUpClass("SBHWidgetContainerViewController");
	Class host = objc_lookUpClass("SBHWidgetViewController");
	if (inspect_list && original[StackKeep] && child && host && icon &&
	    today_method(icon, @selector(customIconImageViewController), "@16@0:8") &&
	    today_method(child, @selector(_widgetHostViewController), "@16@0:8") &&
	    today_method(host, @selector(_hasScene), "B16@0:8") &&
	    today_method(host, @selector(performBatchUpdate:), "v24@0:8@?16"))
		install(GridEnumeration, "SBIconListView", false, "enumerateIconViewsUsingBlock:",
		    "v24@0:8@?16", (IMP)grid_enumeration);
	if (profile_grids || original[GridEnumeration])
		install(GridContent, "SBIconListView", false, "setContentVisibility:", "v24@0:8Q16", (IMP)grid_content);
	if (profile_grids) {
		install(ProfileMode, "SBHWidgetStackViewController", false, "setPresentationMode:", "v24@0:8q16", (IMP)profile_mode);
		install(ProfileStatus, "SBHWidgetStackViewController", false, "setUserVisibilityStatus:", "v24@0:8Q16", (IMP)profile_status);
		install(ProfilePause, "SBHWidgetStackViewController", false, "setPauseReasons:", "v24@0:8Q16", (IMP)profile_pause);
		if (original[StackKeep])
			install(ProfileStack, "SBHWidgetStackViewController", false, "_updateWidgetViewsWithAnimationUpdateMode:",
			    "v24@0:8q16", (IMP)profile_stack);
	}
	if (original[HomePages] && original[HomeLeaving] && today_method(root, @selector(isRotating), "B16@0:8") &&
	    today_method(root, @selector(contentVisibility), "Q16@0:8") &&
	    today_method(root, @selector(firstIconPageIndex), "q16@0:8") &&
	    today_method(root, @selector(currentPageIndex), "q16@0:8") &&
	    today_method(root, @selector(iconListViews), "@16@0:8"))
		install(HomeGridUpdate, "SBRootFolderView", false, "updateIconListIndexAndVisibility:",
		    "v20@0:8B16", (IMP)home_grid_update);
	if (original[HomeGridUpdate] && original[HomeEntering] && can_bridge && can_prime_pair)
		install(HomeVisibility, "SBRootFolderView", false, "setContentVisibility:",
		    "v24@0:8Q16", (IMP)home_visibility);
}
