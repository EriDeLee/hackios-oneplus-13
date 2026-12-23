/* 23G90 discards the header's status bar at the end of dismissal. Its
 * next init builds two new status views for the same screen. Prepare ONE
 * fresh, never-presented instance on the main loop after dismissal. The
 * native header still attaches it, sets orientation, alignment and delegate,
 * prepares it for presentation and performs layout on the real opening. */
@protocol DodgePocket <NSObject>
- (NSUInteger)mode;
- (UIView *)statusBar;
@end
@protocol DodgeBar <NSObject>
+ (Class)statusBarClass;
- (id)delegate;
@end
typedef UIView<DodgePocket> *Pocket;
typedef UIView<DodgeBar> *ControlBar;
typedef id (*BarInit)(id, SEL, CGRect, id);
typedef void (*PocketMode)(id, SEL, NSUInteger, NSInteger);

typedef struct {
	Pocket pocket;
	NSInteger orientation;
	NSUInteger mode;
	CGRect frame;
	ControlBar bar;
	bool took;
	unsigned checks;
} OpeningBar;

static OpeningBar *opening_bar;
static bool header_opened;
static unsigned expired_header;
static struct {
	unsigned generation;
	NSHashTable *owners;
	CGRect frame;
	Class style;
	NSUInteger mode;
	NSInteger orientation;
	UITraitCollection *traits;
	ControlBar fresh;
	double prepared;
	bool initial, renewed;
} next_bar;

static void
forget_bar(void)
{
	next_bar.generation++;
	expired_header = 0;
	next_bar.initial = false;
	next_bar.renewed = false;
	[next_bar.owners removeAllObjects];
	[next_bar.traits release];
	next_bar.traits = nil;
	ControlBar discarded = next_bar.fresh;
	next_bar.fresh = nil;
	[discarded release];
}

static bool
same_header(Pocket pocket, Class<DodgeBar> cls)
{
	return [next_bar.owners containsObject:pocket] && pocket.window.windowScene.screen &&
	    [next_bar.owners containsObject:pocket.window] &&
	    [next_bar.owners containsObject:pocket.window.windowScene.screen] &&
	    [next_bar.traits isEqual:pocket.traitCollection] && next_bar.style == [cls statusBarClass];
}

static id
control_bar_init(id obj, SEL cmd, CGRect frame, id screen)
{
	BarInit init = (BarInit)original[ControlBarInit];
	OpeningBar *request = [NSThread isMainThread] ? opening_bar : NULL;
	if (!request || object_getClass(obj) != objc_lookUpClass("CCUIStatusBar"))
		return init(obj, cmd, frame, screen);
	opening_bar = NULL;  /* Only the first direct construction inside setMode. */
	Pocket pocket = request->pocket;
	Class<DodgeBar> cls = object_getClass(obj);
	ControlBar bar = next_bar.fresh;
	request->checks = (screen && screen == pocket.window.windowScene.screen ? 1u : 0u) |
	    (CGRectEqualToRect(frame, pocket.bounds) ? 2u : 0u) |
	    (!CGRectIsEmpty(frame) ? 4u : 0u) | (request->orientation == 1 ? 8u : 0u);
	bool eligible = request->checks == 15;
	if (eligible && bar && next_bar.mode == request->mode && next_bar.orientation == request->orientation &&
	    same_header(pocket, cls) && CGRectEqualToRect(next_bar.frame, frame) &&
	    CACurrentMediaTime() - next_bar.prepared < (next_bar.initial ? 24 : 3) && object_getClass(bar) == cls &&
	    !bar.superview && !bar.window && ![bar delegate] && CGRectEqualToRect(bar.frame, frame)) {
		/* Transfer the unused init's +1 to the original caller. */
		next_bar.fresh = nil;
		[obj release];
		request->took = true;
		if (next_bar.renewed) note_once(ControlRenewedTaken, "Control renewed header consumed");
		else if (next_bar.initial) note_once(ControlInitialTaken, "Control initial header consumed");
		note_once(ControlBarTaken, "Control fresh header consumed");
	} else {
		bar = init(obj, cmd, frame, screen);
	}
	forget_bar();
	if (eligible && bar && object_getClass(bar) == cls) {
		request->frame = frame;
		request->bar = bar;
	}
	return bar;
}

static void
prepare_bar(unsigned generation)
{
	if (generation != next_bar.generation) return;
	id<DodgePanel> panel = [loaded_panels anyObject];
	UIView *root = [panel viewIfLoaded];
	Class<DodgeBar> cls = objc_lookUpClass("CCUIStatusBar");
	Pocket pocket = nil;
	for (id owner in next_bar.owners)
		if (object_getClass(owner) == objc_lookUpClass("CCUIHeaderPocketView")) pocket = owner;
	unsigned checks = (pocket && root && loaded_panels.count == 1 ? 1u : 0u) |
	    (root.hidden && ![panel isActive] && ![panel presentationState] ? 2u : 0u) |
	    (root && [pocket isDescendantOfView:root] ? 4u : 0u) |
	    (pocket && ![pocket mode] && ![pocket statusBar] ? 8u : 0u) |
	    (pocket && same_header(pocket, cls) ? 16u : 0u);
	if (checks != 31 || next_bar.fresh) {
		if (profile_grids) grid_sample("defer", "control", CACurrentMediaTime(), checks, 1, 0);
		forget_bar();
		return;
	}
	double start = CACurrentMediaTime();
	BarInit init = (BarInit)original[ControlBarInit];
	ControlBar bar = init([(Class)cls alloc], sel_registerName("initWithFrame:screen:"),
	    next_bar.frame, pocket.window.windowScene.screen);
	if (!bar || generation != next_bar.generation || [pocket mode] || [pocket statusBar] ||
	    bar.window || bar.superview || [bar delegate]) {
		[bar release];
		return;
	}
	next_bar.fresh = bar;
	next_bar.prepared = CACurrentMediaTime();
	if (profile_grids) grid_sample("fresh", "control", start, next_bar.mode, 0, 1);
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (next_bar.initial ? 24 : 3) * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
		if (generation != next_bar.generation) return;
		bool expired = renew_header && next_bar.initial && !next_bar.renewed && !header_opened;
		forget_bar();
		if (expired && next_bar.generation == generation + 1) expired_header = next_bar.generation;
	});
}

/* R194–212: the first portrait activation rebuilt the header in about
 * 12 ms. Prepare a single unattached bar only if the hidden panel already
 * owns its real pocket. No activation or visibility transitions. The init
 * hook rechecks all dimensions, traits, owners, mode and orientation. */
static void
prepare_initial_header(unsigned generation, unsigned visibility, unsigned expected)
{
	if (!ready || !launch_attempted || header_opened || generation != home_generation ||
	    visibility != visibility_generation || !original[ControlBarInit] || !original[ProfilePocket] ||
	    !original[HomeVisibility] || next_bar.generation != expected || next_bar.fresh || opening_bar ||
	    loaded_panels.count != 1 || home_managers.count != 1) return;
	id<DodgeHomeManager> manager = [home_managers anyObject];
	if (![manager isRootFolderContentVisible] || [manager isEditing] || [manager isRootFolderScrolling] ||
	    [manager isShowingOrTransitioningToLeadingCustomView] || [manager isShowingModalInteraction]) return;
	id<DodgePanel> panel = [loaded_panels anyObject];
	if (object_getClass(panel) != objc_lookUpClass("CCUIMainViewController") ||
	    !today_method(object_getClass(panel), @selector(overlayHeaderView), "@16@0:8")) return;
	UIView *root = [panel viewIfLoaded];
	if (!root || !root.hidden || [panel isActive] || [panel presentationState] ||
	    root.bounds.size.width != 360 || root.bounds.size.height != 792) return;
	Pocket pocket = (Pocket)[panel overlayHeaderView];
	if (!pocket || object_getClass(pocket) != objc_lookUpClass("CCUIHeaderPocketView") ||
	    [pocket mode] || [pocket statusBar] || ![pocket isDescendantOfView:root] ||
	    !pocket.window || root.window != pocket.window || !pocket.window.windowScene.screen ||
	    !pocket.traitCollection || CGRectIsEmpty(pocket.bounds)) return;
	uint32_t pages = 0;
	size_t n = sizeof(pages);
	if (sysctlbyname("kern.memorystatus_available_pages", &pages, &n, NULL, 0) ||
	    n != sizeof(pages) || pages == UINT32_MAX || pages < 65536 ||
	    [NSProcessInfo processInfo].thermalState >= NSProcessInfoThermalStateSerious) return;
	Class<DodgeBar> cls = objc_lookUpClass("CCUIStatusBar");
	if (header_opened || generation != home_generation || visibility != visibility_generation ||
	    next_bar.generation != expected || next_bar.fresh || opening_bar) return;
	if (!next_bar.owners) next_bar.owners = [[NSHashTable weakObjectsHashTable] retain];
	[next_bar.owners addObject:pocket];
	[next_bar.owners addObject:pocket.window];
	[next_bar.owners addObject:pocket.window.windowScene.screen];
	next_bar.frame = pocket.bounds;
	next_bar.orientation = 1;
	next_bar.mode = 1;
	next_bar.style = [cls statusBarClass];
	next_bar.traits = [pocket.traitCollection copy];
	next_bar.initial = true;
	next_bar.renewed = expected != 0;
	prepare_bar(++next_bar.generation);
	if (!next_bar.fresh && next_bar.initial) forget_bar();
}

static void
schedule_initial_header(void)
{
	unsigned generation = home_generation, visibility = visibility_generation;
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 8 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
		[[NSRunLoop mainRunLoop] performInModes:@[NSDefaultRunLoopMode] block:^{
			@autoreleasepool {
				prepare_initial_header(generation, visibility, 0);
				note_once(ControlInitial, next_bar.initial && next_bar.fresh ?
				    "Control initial header prepared" : "Control initial header skipped");
			}
		}];
	});
}

/* R219: the first header expired during desktop motion, long before the
 * first Control pull. Only a settled Home restoration can spend this one
 * opportunity. Never retain a view across expiry or extend the 24 s TTL. */
static void
renew_expired_header(void)
{
	unsigned expected = expired_header;
	if (!expected || expected != next_bar.generation || header_opened || !renew_header) return;
	expired_header = 0;
	unsigned generation = home_generation, visibility = visibility_generation;
	[[NSRunLoop mainRunLoop] performInModes:@[NSDefaultRunLoopMode] block:^{
		@autoreleasepool {
			if (generation != home_generation || visibility != visibility_generation ||
			    expected != next_bar.generation || header_opened || home_managers.count != 1 || !ready) return;
			id<DodgeHomeManager> manager = [home_managers anyObject];
			id<DodgeRootController> controller = [manager rootFolderController];
			if (![controller isKindOfClass:objc_lookUpClass("SBRootFolderController")] ||
			    ![controller isViewLoaded]) return;
			id<DodgeHomePages> pages = [controller rootFolderView];
			if (![pages isKindOfClass:objc_lookUpClass("SBRootFolderView")] || !home_pair_active(pages) ||
			    [pages contentVisibility] || [pages isScrolling] || [pages currentPageIndex] != [pages firstIconPageIndex])
				return;
			UIWindow *window = [(UIView *)pages window];
			if (!window || window.hidden || !window.windowScene ||
			    window.windowScene.activationState != UISceneActivationStateForegroundActive) return;
			prepare_initial_header(generation, visibility, expected);
			note_once(ControlRenewed, next_bar.renewed && next_bar.fresh ?
			    "Control renewed header prepared" : "Control renewed header skipped");
		}
	}];
}

static void
control_mode(Pocket pocket, SEL cmd, NSUInteger mode, NSInteger orientation)
{
	PocketMode set = (PocketMode)original[ProfilePocket];
	if (![NSThread isMainThread] || !ready || !original[ControlBarInit] ||
	    object_getClass(pocket) != objc_lookUpClass("CCUIHeaderPocketView")) {
		set(pocket, cmd, mode, orientation);
		return;
	}
	NSUInteger previous = [pocket mode];
	if (mode && warm_header) header_opened = true;
	OpeningBar scope = {.pocket = pocket, .mode = mode, .orientation = orientation};
	OpeningBar *outer = opening_bar;
	opening_bar = !previous && (mode == 1 || mode == 2) ? &scope : NULL;
	double start = profile_grids ? CACurrentMediaTime() : 0;
	@try {
		set(pocket, cmd, mode, orientation);
	} @finally {
		opening_bar = outer;
	}
	if (start && panel_times) panel_add(&panel_times->pocket, start);
	if (previous == mode) return;
	if (scope.bar && [pocket statusBar] == scope.bar && [pocket mode] == mode && pocket.window.windowScene.screen) {
		if (!next_bar.owners) next_bar.owners = [[NSHashTable weakObjectsHashTable] retain];
		[next_bar.owners addObject:pocket];
		[next_bar.owners addObject:pocket.window];
		[next_bar.owners addObject:pocket.window.windowScene.screen];
		next_bar.frame = scope.frame;
		next_bar.orientation = orientation;
		next_bar.mode = mode;
		next_bar.style = [(Class<DodgeBar>)object_getClass(scope.bar) statusBarClass];
		next_bar.traits = [pocket.traitCollection copy];
	} else if (!mode && previous == next_bar.mode && [next_bar.owners containsObject:pocket]) {
		unsigned generation = ++next_bar.generation;
		[[NSRunLoop mainRunLoop] performInModes:@[NSDefaultRunLoopMode] block:^{ prepare_bar(generation); }];
	} else forget_bar();
	if (start) grid_sample("header", "control", start, mode, scope.checks, scope.took);
}

static void
install_control_bar(void)
{
	if (original[ProfilePocket]) return;
	Class pocket = objc_lookUpClass("CCUIHeaderPocketView"), bar = objc_lookUpClass("CCUIStatusBar");
	if (!pocket || !bar || !today_method(pocket, @selector(mode), "Q16@0:8") ||
	    !today_method(pocket, @selector(statusBar), "@16@0:8") ||
	    !today_method(bar, @selector(delegate), "@16@0:8") ||
	    !today_method(object_getClass(bar), @selector(statusBarClass), "#16@0:8")) return;
	install(ControlBarInit, "CCUIStatusBar", false, "initWithFrame:screen:",
	    "@56@0:8{CGRect={CGPoint=dd}{CGSize=dd}}16@48", (IMP)control_bar_init);
	if (original[ControlBarInit]) install(ProfilePocket, "CCUIHeaderPocketView", false,
	    "setMode:orientationHint:", "v32@0:8Q16q24", (IMP)control_mode);
}
