/* 23G90 UIKit / SystemStatusUI. Use UIKit types for the ABI, but do not
 * make the early progress process load UIKit to resolve class symbols. */
@protocol DodgeRegions <NSObject>
- (id)regions;
- (UIView *)contentView;
@end

static char moved_layer_key, moved_delta_key, keyboard_key, adjusting_key;

static void
restore_trailing(UIView *bar)
{
	CALayer *target = objc_getAssociatedObject(bar, &moved_layer_key);
	if (!target) return;
	CGFloat previous = [objc_getAssociatedObject(bar, &moved_delta_key) doubleValue];
	if (CATransform3DEqualToTransform(target.transform, CATransform3DMakeTranslation(previous, 0, 0))) {
		[CATransaction begin];
		[CATransaction setDisableActions:YES];
		target.transform = CATransform3DIdentity;
		[CATransaction commit];
	}
	objc_setAssociatedObject(bar, &moved_layer_key, nil, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
	objc_setAssociatedObject(bar, &moved_delta_key, nil, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
}

static UIView *
find_battery(UIView *view, unsigned depth)
{
	if (!view || !depth || view.hidden || view.alpha < 0.01) return nil;
	const char *cls = object_getClassName(view);
	if (!strcmp(cls, "STUIStatusBarBatteryView") || !strcmp(cls, "_UIStatusBarBatteryView") ||
	    !strcmp(cls, "STUIStatusBarStaticBatteryView") || !strcmp(cls, "_UIStatusBarStaticBatteryView") ||
	    !strcmp(cls, "_UIBatteryView")) return view;
	for (UIView *child in view.subviews) {
		UIView *battery = find_battery(child, depth - 1);
		if (battery) return battery;
	}
	return nil;
}

/* R34 measured 20 pt before the clock but 49.75 after the battery.
 * Measure the actual trailing group on every layout: adding Wi-Fi or
 * changing the battery style must not push an indicator off the panel. */
static void
place_trailing(UIView *bar, unsigned slot)
{
	UIView *battery = find_battery(bar, 12);
	if (!battery) return;
	CGRect icon = [bar convertRect:battery.bounds fromView:battery];
	CGFloat right = CGRectGetMaxX(icon);
	if (!(right >= 280 && right <= 340 && CGRectGetWidth(icon) >= 12 && CGRectGetWidth(icon) <= 48)) return;
	id regions = [bar respondsToSelector:@selector(regions)] ? [(id<DodgeRegions>)bar regions] : nil;
	if ([regions isKindOfClass:[NSDictionary class]]) regions = [regions allValues];
	if (![regions isKindOfClass:[NSArray class]]) regions = nil;
	UIView *group = nil;
	for (id<DodgeRegions> region in regions) {
		if (![region respondsToSelector:@selector(contentView)]) continue;
		UIView *view = [region contentView];
		if (!view || view == bar || view == battery || ![battery isDescendantOfView:view]) continue;
		if (CGRectGetMinX([bar convertRect:view.bounds fromView:view]) >= 190) group = view;
	}
	/* A region may be backed by a layout guide, with no content view.
	 * In that case use the largest trailing-only ancestor of the icon. */
	if (!group) {
		for (UIView *v = battery.superview; v && v != bar; v = v.superview) {
			CGRect frame = [bar convertRect:v.bounds fromView:v];
			if (CGRectGetMinX(frame) < 190) break;
			if (CGRectGetWidth(frame) >= CGRectGetWidth(icon)) group = v;
		}
	}
	if (!group || !CATransform3DIsIdentity(group.layer.transform)) return;
	CGFloat dx = floor((CGRectGetWidth(bar.bounds) - 20 - right) * 4) / 4;
	if (dx < 0.5 || dx > 40) return;
	/* Other visible items in the group can extend beyond the battery. */
	for (UIView *child in group.subviews) {
		if (child.hidden || child.alpha < 0.01) continue;
		CGRect rect = [bar convertRect:child.bounds fromView:child];
		if (CGRectGetMaxX(rect) > right && CGRectGetWidth(rect) < CGRectGetWidth(group.bounds))
			dx = MIN(dx, CGRectGetWidth(bar.bounds) - 16 - CGRectGetMaxX(rect));
	}
	if (dx < 0.5) return;
	group.layer.transform = CATransform3DMakeTranslation(dx, 0, 0);
	objc_setAssociatedObject(bar, &moved_layer_key, group.layer, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
	objc_setAssociatedObject(bar, &moved_delta_key, @(dx), OBJC_ASSOCIATION_RETAIN_NONATOMIC);
	char text[96];
	snprintf(text, sizeof(text), "trailing region right %.2f shift %.2f pt", (double)right, (double)dx);
	note_once(slot, text);
}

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
