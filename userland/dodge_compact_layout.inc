/* 23G90 UIKit / SystemStatusUI. Use UIKit types for the ABI, but do not
 * make the early progress process load UIKit to resolve class symbols. */
@protocol DodgeAxis <NSObject>
- (NSInteger)alignment;
- (id)dynamicHidingDelegate;
@end

@protocol DodgeProvider <NSObject>
- (UILayoutGuide *)mainRegionsLayoutGuide;
@end

@protocol DodgeAnchor <NSObject>
- (NSLayoutXAxisAnchor *)trailingAnchor;
@end

@protocol DodgeStatus <NSObject>
- (UIView *)containerView;
- (id)regionWithIdentifier:(NSString *)identifier;
- (id)layoutItem;
@end

static char keyboard_key, adjusting_key;

/* 23G90 DynamicSplit uses alignment 3 for the clock and 4 for the
 * trailing group. SquishyLayout pins a new guide to both ends of the
 * actual items, then centers that guide in the region. Replace just the
 * last equality before activation. The full-width main guide ends at
 * the screen edge. Adding Wi-Fi must grow the group toward the hole. */
typedef NSArray *(*AxisLayout)(id, SEL, NSArray *, id, id, NSInteger);

static NSArray *
status_constraints(unsigned slot, id<DodgeAxis> layout, SEL cmd, NSArray *items,
    id guides, id container, NSInteger axis)
{
	NSArray *native = ((AxisLayout)original[slot])(layout, cmd, items, guides, container, axis);
	if (axis != 0 || !container || !items.count || ![native isKindOfClass:[NSArray class]] ||
	    ![layout respondsToSelector:@selector(alignment)] || [layout alignment] != 4 ||
	    ![layout respondsToSelector:@selector(dynamicHidingDelegate)]) return native;
	id<DodgeProvider> provider = [layout dynamicHidingDelegate];
	Class split = objc_lookUpClass(slot == SystemBattery ? "STUIStatusBarVisualProvider_DynamicSplit" :
	    "_UIStatusBarVisualProvider_DynamicSplit");
	if (!split || ![provider isKindOfClass:split] ||
	    ![provider respondsToSelector:@selector(mainRegionsLayoutGuide)]) return native;
	UILayoutGuide *main = [provider mainRegionsLayoutGuide];
	if (!main) return native;
	CGFloat width = CGRectGetWidth(main.owningView.bounds);
	if (width >= 700) return native;
	NSUInteger center = NSNotFound;
	id<DodgeAnchor> group = nil;
	for (NSUInteger i = 0; i < native.count; i++) {
		NSLayoutConstraint *rule = native[i];
		if (rule.firstAttribute != NSLayoutAttributeCenterX || rule.secondAttribute != NSLayoutAttributeCenterX ||
		    rule.secondItem != container || rule.relation != NSLayoutRelationEqual || rule.multiplier != 1 ||
		    rule.active) continue;
		if (center != NSNotFound) return native;
		center = i;
		group = rule.firstItem;
	}
	if (![group respondsToSelector:@selector(trailingAnchor)]) return native;
	bool leading = false, trailing = false;
	for (NSLayoutConstraint *rule in native) {
		if (rule.firstItem != group || rule.relation != NSLayoutRelationEqual || rule.multiplier != 1 ||
		    rule.firstAttribute != rule.secondAttribute) continue;
		if (rule.firstAttribute == NSLayoutAttributeLeading) leading = true;
		if (rule.firstAttribute == NSLayoutAttributeTrailing) trailing = true;
	}
	if (!leading || !trailing) return native;
	NSLayoutConstraint *edge = [[group trailingAnchor] constraintEqualToAnchor:main.trailingAnchor constant:-20];
	edge.priority = [(NSLayoutConstraint *)native[center] priority];
	NSMutableArray *updated = [NSMutableArray arrayWithArray:native];
	updated[center] = edge;
	note_once(slot, "trailing region right anchor 20 pt");
	return updated;
}

/* SpringBoard also reuses status bars created before presentation. An
 * already installed centering constraint is not rebuilt on every scene
 * switch. Correct its existing constant from the live guide rectangle.
 * A guide already anchored at the edge has no center equality to adjust. */
static void
align_existing_region(UIView<DodgeStatus> *bar, unsigned slot)
{
	if (![bar respondsToSelector:@selector(containerView)] ||
	    ![bar respondsToSelector:@selector(regionWithIdentifier:)]) return;
	UIView *container = [bar containerView];
	id<DodgeStatus> region = [bar regionWithIdentifier:@"trailing"];
	if (!container || ![region respondsToSelector:@selector(layoutItem)]) return;
	id target = [region layoutItem];
	if (!target) return;
	for (NSLayoutConstraint *rule in container.constraints) {
		if (rule.secondItem != target || rule.firstAttribute != NSLayoutAttributeCenterX ||
		    rule.secondAttribute != NSLayoutAttributeCenterX || rule.multiplier != 1 ||
		    rule.relation != NSLayoutRelationEqual || !rule.active) continue;
		UILayoutGuide *group = rule.firstItem;
		if (![group respondsToSelector:@selector(layoutFrame)] ||
		    ![group respondsToSelector:@selector(owningView)] || group.owningView != container) continue;
		CGRect frame = [bar convertRect:group.layoutFrame fromView:container];
		CGFloat right = CGRectGetMaxX(frame);
		if (CGRectGetMinX(frame) < 190 || CGRectGetWidth(frame) < 12 || !(right >= 280 && right < 339.75))
			continue;
		CGFloat movement = 340 - right;
		if (movement > 40 || fabs(rule.constant + movement) > 42) continue;
		rule.constant += movement;
		note_once(slot, "reused trailing region aligned");
		return;
	}
}

#define AXIS_ENTRY(fn, slot) \
	static NSArray *fn(id layout, SEL cmd, NSArray *items, id guides, id container, NSInteger axis) \
	{ return status_constraints(slot, layout, cmd, items, guides, container, axis); }
AXIS_ENTRY(system_constraints, SystemBattery)
AXIS_ENTRY(app_constraints, AppBattery)
#undef AXIS_ENTRY

/* OBDevice's screen-class switch has no case for this 4x panel. Ask
 * the same framework for the width-specific template instead. */
static NSUInteger
screen_template(id<DodgeOnboarding> device, SEL cmd)
{
	NSUInteger type = ((NSUInteger (*)(id, SEL))original[ScreenTemplate])(device, cmd);
	if (type || ![device respondsToSelector:@selector(type)] || [device type] != 1 ||
	    ![device respondsToSelector:@selector(templateTypeForBoundsWidth:)]) return type;
	NSUInteger compact = [device templateTypeForBoundsWidth:360];
	if (compact != 8) return type;
	note_once(ScreenTemplate, "compact onboarding template 360");
	return compact;
}

static bool
is_join_sheet(id sheet)
{
	Class cls = objc_lookUpClass("WFOtherNetworkViewController");
	return cls && [sheet isKindOfClass:cls];
}

/* OBWelcomeController also caches a template on the instance. If the
 * sheet was initialized before OBDevice's override, ask OBK for the
 * compact template's own margins rather than hardcoding a second set. */
static NSDirectionalEdgeInsets
join_insets(id sheet, SEL cmd, NSUInteger type)
{
	typedef NSDirectionalEdgeInsets (*Insets)(id, SEL, NSUInteger);
	Insets get = (Insets)original[JoinInsets];
	NSDirectionalEdgeInsets value = get(sheet, cmd, type);
	if (!type && value.leading == 0 && value.trailing == 0 && is_join_sheet(sheet))
		value = get(sheet, cmd, 8);
	if (value.leading > 0 && value.trailing > 0 && is_join_sheet(sheet))
		note_once(JoinInsets, "Wi-Fi header margins active");
	return value;
}

static void
join_header(UIViewController<DodgeOnboarding> *sheet, SEL cmd)
{
	((void (*)(id, SEL))original[JoinHeader])(sheet, cmd);
	if (![sheet respondsToSelector:@selector(headerView)]) return;
	id<DodgeOnboarding> header = (id<DodgeOnboarding>)[sheet headerView];
	if (![header respondsToSelector:@selector(setForceCenterAlignment:)]) return;
	[header setForceCenterAlignment:YES];
	(void)sheet.view.keyboardLayoutGuide;
	note_once(JoinHeader, "Wi-Fi join header centered");
}

/* Work from row rectangles, never field contents. Keep the first two
 * rows above the docked keyboard. Respect Apple's adjusted insets,
 * including a change of keyboard height or a subsequent dismissal. */
static void
reveal_join_rows(UIViewController<DodgeOnboarding> *sheet, bool shown)
{
	if (!sheet.isViewLoaded || !sheet.view.window || ![sheet respondsToSelector:@selector(tableView)]) return;
	UITableView *table = [sheet tableView];
	if (!table || table.dragging || table.decelerating || objc_getAssociatedObject(table, &adjusting_key)) return;
	UIView *root = sheet.view;
	CGRect keyboard = CGRectIntersection(root.bounds, root.keyboardLayoutGuide.layoutFrame);
	BOOL docked = CGRectGetHeight(keyboard) > 80 && CGRectGetWidth(keyboard) >= CGRectGetWidth(root.bounds) * 0.8;
	NSArray *old = objc_getAssociatedObject(table, &keyboard_key);
	UIEdgeInsets inset = table.contentInset;
	CGFloat extra = old && fabs(inset.bottom - [old[0] doubleValue]) < 0.25 ? [old[1] doubleValue] : 0;
	CGFloat bottom = inset.bottom - extra;
	CGFloat overlap = 0;
	CGRect rows = CGRectNull;
	if (docked && CGRectGetWidth(root.window.bounds) == 360 && table.numberOfSections > 0) {
		NSInteger remaining = 2;
		for (NSInteger s = 0; s < table.numberOfSections && remaining; s++) {
			NSInteger count = MIN(remaining, [table numberOfRowsInSection:s]);
			for (NSInteger i = 0; i < count; i++)
				rows = CGRectUnion(rows, [table rectForRowAtIndexPath:[NSIndexPath indexPathForRow:i inSection:s]]);
			remaining -= count;
		}
		CGRect cover = [table convertRect:keyboard fromView:root];
		overlap = MAX(0, CGRectGetMaxY(table.bounds) - CGRectGetMinY(cover));
	}
	if (CGRectIsEmpty(rows)) overlap = 0;
	if (!overlap && !old) return;
	objc_setAssociatedObject(table, &adjusting_key, @YES, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
	CGFloat add = overlap ? MAX(0, overlap + 8 - (table.adjustedContentInset.bottom - extra)) : 0;
	if (fabs(inset.bottom - (bottom + add)) >= 0.25) {
		inset.bottom = bottom + add;
		table.contentInset = inset;
	}
	if (overlap && !CGRectIsEmpty(rows)) {
		if (shown || !old || fabs([old[2] doubleValue] - overlap) >= 0.25 ||
		    fabs([old[3] doubleValue] - CGRectGetMaxY(rows)) >= 0.25) {
			CGFloat available = CGRectGetHeight(table.bounds) - overlap - 8 - table.adjustedContentInset.top;
			if (available >= CGRectGetHeight(rows)) {
				CGFloat delta = CGRectGetMaxY(rows) + overlap + 8 - CGRectGetMaxY(table.bounds);
				if (delta > 0) [table setContentOffset:CGPointMake(table.contentOffset.x, table.contentOffset.y + delta)
				    animated:NO];
				if (CGRectGetMaxY(rows) + overlap <= CGRectGetMaxY(table.bounds))
					note_once(JoinKeyboard, "Wi-Fi rows above keyboard");
			}
		}
		objc_setAssociatedObject(table, &keyboard_key, @[@(inset.bottom), @(add), @(overlap), @(CGRectGetMaxY(rows))],
		    OBJC_ASSOCIATION_RETAIN_NONATOMIC);
	} else {
		objc_setAssociatedObject(table, &keyboard_key, nil, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
	}
	objc_setAssociatedObject(table, &adjusting_key, nil, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
}

static void
join_layout(UIViewController<DodgeOnboarding> *sheet, SEL cmd)
{
	((void (*)(id, SEL))original[JoinLayout])(sheet, cmd);
	if (is_join_sheet(sheet)) reveal_join_rows(sheet, false);
}

static void
join_keyboard(UIViewController<DodgeOnboarding> *sheet, SEL cmd, id note)
{
	((void (*)(id, SEL, id))original[JoinKeyboard])(sheet, cmd, note);
	dispatch_async(dispatch_get_main_queue(), ^{ reveal_join_rows(sheet, true); });
}
