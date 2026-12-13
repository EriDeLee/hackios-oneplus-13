/* 23G90: the left-of-home list discards every icon when the page leaves
 * the viewport, even during one uninterrupted drag. Keep the last screen
 * of cells in SpringBoard's own prefetch set for a short reversal. */
@protocol DodgeTodayList <NSObject>
- (NSUInteger)contentVisibility;
- (NSInteger)cellVisibility;
- (NSIndexSet *)visibleGridCellIndexes;
- (NSIndexSet *)prefetchedGridCellIndexes;
- (void)setCellVisibility:(NSInteger)mode visibleGridCellIndexes:(NSIndexSet *)visible
    prefetchedGridCellIndexes:(NSIndexSet *)prefetch;
@end

@protocol DodgeToday <NSObject>
- (NSInteger)location;
- (BOOL)isViewLoaded;
- (BOOL)isEditing;
- (id<DodgeTodayList>)rootIconListView;
@end

typedef void (*TodayAction)(id, SEL);
static char today_key;
static id<DodgeTodayList> cleaning_today;

static void
today_cleanup(id<DodgeToday> controller, SEL cmd)
{
	TodayAction clean = (TodayAction)original[TodayCleanup];
	/* Location 1 is left of Home. Cover Sheet has a different owner (2).
	 * Never load a view just to optimize its disappearance. */
	if (![NSThread isMainThread] || !ready || [controller location] != 1 ||
	    ![controller isViewLoaded] || [controller isEditing]) {
		clean(controller, cmd);
		return;
	}
	id<DodgeTodayList> saved = cleaning_today;
	cleaning_today = [controller rootIconListView];
	if (cleaning_today) note_once(TodayCleanup, "Today home list cleanup");
	@try {
		/* Includes cancelling touch assertions, ending child appearances,
		 * suspending row updates, and finally the list's hideAllIcons. */
		clean(controller, cmd);
	} @finally {
		cleaning_today = saved;
	}
}

static void
today_hide(id<DodgeTodayList> list, SEL cmd)
{
	TodayAction hide = (TodayAction)original[TodayHide];
	if (![NSThread isMainThread] || list != cleaning_today || [list contentVisibility] != 2 ||
	    [list cellVisibility] != 1 || [list prefetchedGridCellIndexes].count) {
		hide(list, cmd);
		return;
	}
	NSIndexSet *cells = [list visibleGridCellIndexes];
	if (![cells isKindOfClass:[NSIndexSet class]] || !cells.count || cells.count > 256) {
		hide(list, cmd);
		return;
	}
	/* The list is already hidden. An empty visible set still hides every
	 * cell, but the native diff retains prefetched views without removing
	 * them from their windows. A normal row update replaces both sets. */
	NSObject *ticket = [[NSObject alloc] init];
	objc_setAssociatedObject(list, &today_key, ticket, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
	[list setCellVisibility:1 visibleGridCellIndexes:[NSIndexSet indexSet] prefetchedGridCellIndexes:cells];
	note_once(TodayHide, "Today cells prefetched");
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 1400 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
		if (objc_getAssociatedObject(list, &today_key) != ticket) return;
		objc_setAssociatedObject(list, &today_key, nil, OBJC_ASSOCIATION_ASSIGN);
		if ([list contentVisibility] == 2 && [list cellVisibility] == 1 &&
		    ![list visibleGridCellIndexes].count && [[list prefetchedGridCellIndexes] isEqualToIndexSet:cells]) {
			hide(list, cmd);
			note_once(TodayExpired, "Today prefetch retired");
		} else if ([list visibleGridCellIndexes].count) {
			note_once(TodayReused, "Today rows reactivated");
		}
	});
	[ticket release];
}

static bool
today_method(Class cls, SEL sel, const char *encoding)
{
	Method method = class_getInstanceMethod(cls, sel);
	const char *type = method ? method_getTypeEncoding(method) : NULL;
	return type && !strcmp(type, encoding);
}

static void
install_today(void)
{
	if (original[TodayCleanup]) return;
	Class today = objc_lookUpClass("SBHTodayViewController"), list = objc_lookUpClass("SBIconListView");
	if (!today || !list || !today_method(today, @selector(location), "q16@0:8") ||
	    !today_method(today, @selector(rootIconListView), "@16@0:8") ||
	    !today_method(today, @selector(isViewLoaded), "B16@0:8") ||
	    !today_method(today, @selector(isEditing), "B16@0:8") ||
	    !today_method(list, @selector(contentVisibility), "Q16@0:8") ||
	    !today_method(list, @selector(cellVisibility), "q16@0:8") ||
	    !today_method(list, @selector(visibleGridCellIndexes), "@16@0:8") ||
	    !today_method(list, @selector(prefetchedGridCellIndexes), "@16@0:8") ||
	    !today_method(list, @selector(setCellVisibility:visibleGridCellIndexes:prefetchedGridCellIndexes:),
	        "v40@0:8q16@24@32")) return;
	install(TodayHide, "SBIconListView", false, "hideAllIcons", "v16@0:8", (IMP)today_hide);
	if (original[TodayHide])
		install(TodayCleanup, "SBHTodayViewController", false, "cleanupViews", "v16@0:8", (IMP)today_cleanup);
}
