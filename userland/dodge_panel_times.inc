/* 23G90, motion profile only. Attribute synchronous work inside the
 * original presentation call. Timings are inclusive and can overlap. */
typedef struct {
	unsigned calls;
	double seconds;
} PanelSlice;

typedef struct {
	bool cover;
	PanelSlice bar, header, provider, page, transition, batch, appearance, clock, element, footer;
	PanelSlice pocket, metrics, items, children;
	PanelSlice layout, frames, adaptive, compact, subtitle, width, maximum, alpha, rect;
	unsigned in_clock;
} PanelTimes;
static PanelTimes *panel_times;

static void
report_panel(const PanelTimes *t, double start)
{
	static unsigned reports;
	if (reports >= 64 || start >= 1200) return;
	reports++;
	char line[224];
#define SLICE(field) t->field.calls, t->field.seconds * 1e6
	if (t->cover) {
		snprintf(line, sizeof(line), "dodge: clock parts %.0f layout %u/%.0f frames %u/%.0f "
		    "adaptive %u/%.0f compact %u/%.0f subtitle %u/%.0f width %u/%.0f "
		    "maximum %u/%.0f alpha %u/%.0f rect %u/%.0f", start * 1e6,
		    SLICE(layout), SLICE(frames), SLICE(adaptive), SLICE(compact), SLICE(subtitle),
		    SLICE(width), SLICE(maximum), SLICE(alpha), SLICE(rect));
		sysctlbyname("kern.annibale.say", NULL, NULL, line, strlen(line) + 1);
		snprintf(line, sizeof(line), "dodge: panel cover %.0f bar %u/%.0f appearance %u/%.0f "
		    "clock %u/%.0f element %u/%.0f footer %u/%.0f", start * 1e6,
		    SLICE(bar), SLICE(appearance), SLICE(clock), SLICE(element), SLICE(footer));
	} else {
		snprintf(line, sizeof(line), "dodge: panel control %.0f bar %u/%.0f header %u/%.0f "
		    "provider %u/%.0f page %u/%.0f transition %u/%.0f batch %u/%.0f "
		    "pocket %u/%.0f metrics %u/%.0f items %u/%.0f children %u/%.0f", start * 1e6,
		    SLICE(bar), SLICE(header), SLICE(provider), SLICE(page), SLICE(transition), SLICE(batch),
		    SLICE(pocket), SLICE(metrics), SLICE(items), SLICE(children));
	}
#undef SLICE
	sysctlbyname("kern.annibale.say", NULL, NULL, line, strlen(line) + 1);
}

/* The outer hooks set and restore the current stack record on the main
 * thread only. Avoid any logging or hierarchy walks inside timed calls. */
static inline void
panel_add(PanelSlice *slice, double start)
{
	slice->calls++;
	slice->seconds += CACurrentMediaTime() - start;
}

#define PANEL_TIME(field, call) do { \
	PanelTimes *t = [NSThread isMainThread] ? panel_times : NULL; \
	double start = t ? CACurrentMediaTime() : 0; \
	call; \
	if (t) panel_add(&t->field, start); \
} while (0)

static id
profile_bar_init(id obj, SEL cmd, CGRect frame, BOOL foreground, BOOL server, id source)
{
	typedef id (*Init)(id, SEL, CGRect, BOOL, BOOL, id);
	id bar;
	PANEL_TIME(bar, bar = ((Init)original[ProfileBarInit])(obj, cmd, frame, foreground, server, source));
	return bar;
}

static void
profile_page_appear(id page, SEL cmd, BOOL animated)
{
	PANEL_TIME(page, ((StackAppearance)original[ProfilePageAppear])(page, cmd, animated));
}

static void
profile_additive(id runner, SEL cmd, id batch, id done)
{
	typedef void (*Run)(id, SEL, id, id);
	PANEL_TIME(batch, ((Run)original[ProfileAdditive])(runner, cmd, batch, done));
}

static void
profile_transition(id panel, SEL cmd, id state, CGPoint velocity, id done)
{
	typedef void (*Update)(id, SEL, id, CGPoint, id);
	PANEL_TIME(transition, ((Update)original[ProfileTransition])(panel, cmd, state, velocity, done));
}

static void
profile_cover_active(id controller, SEL cmd, id reason)
{
	PANEL_TIME(appearance, ((TodayUpdateAction)original[ProfileCoverActive])(controller, cmd, reason));
}

static void
profile_pocket(id obj, SEL cmd, NSUInteger mode, NSInteger orientation)
{
	typedef void (*Mode)(id, SEL, NSUInteger, NSInteger);
	PANEL_TIME(pocket, ((Mode)original[ProfilePocket])(obj, cmd, mode, orientation));
}

static void
profile_bar_items(id obj, SEL cmd, id data, id style, id animations)
{
	typedef void (*Items)(id, SEL, id, id, id);
	PANEL_TIME(items, ((Items)original[ProfileBarItems])(obj, cmd, data, style, animations));
}

static void
profile_children(id obj, SEL cmd, BOOL appearing, BOOL animated)
{
	typedef void (*Children)(id, SEL, BOOL, BOOL);
	/* The category walks child controllers recursively. Charge the
	 * outermost traversal once; retain all child appearance callbacks. */
	static bool nested;
	Children run = (Children)original[ProfileChildren];
	if (![NSThread isMainThread] || !panel_times || nested) {
		run(obj, cmd, appearing, animated);
		return;
	}
	nested = true;
	@try {
		PANEL_TIME(children, run(obj, cmd, appearing, animated));
	} @finally {
		nested = false;
	}
}

static void
profile_clock(id obj, SEL cmd)
{
	PanelTimes *outer = [NSThread isMainThread] ? panel_times : NULL;
	if (outer) outer->in_clock++;
	@try {
		PANEL_TIME(clock, ((TodayAction)original[ProfileClock])(obj, cmd));
	} @finally {
		if (outer) outer->in_clock--;
	}
}

#define PANEL_ENTRY(name, slot, field) \
	static void name(id obj, SEL cmd) { PANEL_TIME(field, ((TodayAction)original[slot])(obj, cmd)); }
PANEL_ENTRY(profile_header, ProfileHeader, header)
PANEL_ENTRY(profile_provider, ProfileProvider, provider)
PANEL_ENTRY(profile_metrics, ProfileMetrics, metrics)
PANEL_ENTRY(profile_clock_element, ProfileClockElement, element)
PANEL_ENTRY(profile_footer, ProfileFooter, footer)
#undef PANEL_ENTRY
#undef PANEL_TIME

/* Time only the calls that actually run inside _updateDateTimeView.
 * UI geometry and text setters also run outside this scope. */
#define CLOCK_TIME(field, call) do { \
	PanelTimes *t = [NSThread isMainThread] ? panel_times : NULL; \
	double start = t && t->in_clock ? CACurrentMediaTime() : 0; \
	call; \
	if (start) panel_add(&t->field, start); \
} while (0)

static CGRect
profile_clock_frames(id obj, SEL cmd, NSUInteger elements, NSUInteger variant, CGRect rect)
{
	typedef CGRect (*Frames)(id, SEL, NSUInteger, NSUInteger, CGRect);
	CGRect result;
	CLOCK_TIME(frames, result = ((Frames)original[ProfileClockFrames])(obj, cmd, elements, variant, rect));
	return result;
}

static void
profile_clock_compact(id obj, SEL cmd, BOOL compact, BOOL animated)
{
	typedef void (*Compact)(id, SEL, BOOL, BOOL);
	CLOCK_TIME(compact, ((Compact)original[ProfileClockCompact])(obj, cmd, compact, animated));
}

static void
profile_clock_alpha(id obj, SEL cmd, double time, double subtitle)
{
	typedef void (*Alpha)(id, SEL, double, double);
	CLOCK_TIME(alpha, ((Alpha)original[ProfileClockAlpha])(obj, cmd, time, subtitle));
}

static void
profile_clock_rect(id obj, SEL cmd, CGRect rect)
{
	CLOCK_TIME(rect, ((void (*)(id, SEL, CGRect))original[ProfileClockRect])(obj, cmd, rect));
}

#define CLOCK_ENTRY(name, slot, field) \
	static void name(id obj, SEL cmd) { CLOCK_TIME(field, ((TodayAction)original[slot])(obj, cmd)); }
CLOCK_ENTRY(profile_clock_layout, ProfileClockLayout, layout)
CLOCK_ENTRY(profile_clock_adaptive, ProfileClockAdaptive, adaptive)
#undef CLOCK_ENTRY
#define CLOCK_SET(name, slot, field, type) \
	static void name(id obj, SEL cmd, type value) { \
		CLOCK_TIME(field, ((void (*)(id, SEL, type))original[slot])(obj, cmd, value)); \
	}
CLOCK_SET(profile_clock_subtitle, ProfileClockSubtitle, subtitle, id)
CLOCK_SET(profile_clock_width, ProfileClockWidth, width, double)
CLOCK_SET(profile_clock_max, ProfileClockMax, maximum, double)
#undef CLOCK_SET
#undef CLOCK_TIME

static void
install_panel_times(void)
{
	install(ProfileBarInit, "STUIStatusBar_Wrapper", false,
	    "_initWithFrame:showForegroundView:wantsServer:inProcessStateProvider:",
	    "@64@0:8{CGRect={CGPoint=dd}{CGSize=dd}}16B48B52@56", (IMP)profile_bar_init);
	install(ProfileHeader, "CCUIHeaderPocketView", false, "layoutSubviews", "v16@0:8", (IMP)profile_header);
	install(ProfileProvider, "CCUIOverlayStatusBarPresentationProvider", false,
	    "layoutViews", "v16@0:8", (IMP)profile_provider);
	install(ProfilePageAppear, "CCUIPagingViewController", false,
	    "viewWillAppear:", "v20@0:8B16", (IMP)profile_page_appear);
	install(ProfileTransition, "CCUIMainViewController", false,
	    "_updatePresentationForTransitionState:gestureVelocity:withCompletionHander:",
	    "v48@0:8@16{CGPoint=dd}24@?40", (IMP)profile_transition);
	install(ProfileAdditive, "CCUIAnimationRunner", false, "additivelyRunAnimationBatch:withCompletionBlock:",
	    "v32@0:8@16@?24", (IMP)profile_additive);
	install(ProfileCoverActive, "CSCoverSheetViewController", false, "_updateActiveAppearanceForReason:",
	    "v24@0:8@16", (IMP)profile_cover_active);
	install(ProfileClock, "CSCoverSheetViewController", false, "_updateDateTimeView", "v16@0:8", (IMP)profile_clock);
	install(ProfileClockElement, "CSProminentDisplayViewController", false,
	    "_createOrDestroyTimeElementIfNecessary", "v16@0:8", (IMP)profile_clock_element);
	install(ProfileFooter, "CSFixedFooterViewController", false,
	    "_addStatusTextViewControllerIfNecessary", "v16@0:8", (IMP)profile_footer);
	install(ProfilePocket, "CCUIHeaderPocketView", false, "setMode:orientationHint:",
	    "v32@0:8Q16q24", (IMP)profile_pocket);
	install(ProfileMetrics, "CCUIStatusBar", false, "_updateMetricsIfNeeded", "v16@0:8", (IMP)profile_metrics);
	install(ProfileBarItems, "STUIStatusBar", false, "_updateDisplayedItemsWithData:styleAttributes:extraAnimations:",
	    "v40@0:8@16@24@32", (IMP)profile_bar_items);
	install(ProfileChildren, "UIViewController", false, "ccui_safelyBeginAppearanceTransitionForChildViewControllers:animated:",
	    "v24@0:8B16B20", (IMP)profile_children);
	install(ProfileClockLayout, "CSCoverSheetView", false, "_layoutDateView", "v16@0:8", (IMP)profile_clock_layout);
	install(ProfileClockFrames, "CSProminentLayoutController", false, "frameForElements:variant:withBoundingRect:",
	    "{CGRect={CGPoint=dd}{CGSize=dd}}64@0:8Q16Q24{CGRect={CGPoint=dd}{CGSize=dd}}32", (IMP)profile_clock_frames);
	install(ProfileClockAdaptive, "SBFLockScreenDateView", false, "_updateAdaptiveTime",
	    "v16@0:8", (IMP)profile_clock_adaptive);
	install(ProfileClockCompact, "CSProminentDisplayViewController", false, "setShowsCompactTime:animated:",
	    "v24@0:8B16B20", (IMP)profile_clock_compact);
	install(ProfileClockSubtitle, "SBFLockScreenDateView", false, "setCustomSubtitleView:",
	    "v24@0:8@16", (IMP)profile_clock_subtitle);
	install(ProfileClockWidth, "SBFLockScreenDateView", false, "setMaximumSubtitleWidth:",
	    "v24@0:8d16", (IMP)profile_clock_width);
	install(ProfileClockMax, "SBFLockScreenDateView", false, "setMaximumAdaptiveTimeTextHeight:",
	    "v24@0:8d16", (IMP)profile_clock_max);
	install(ProfileClockAlpha, "SBFLockScreenDateView", false, "setTimeAlpha:subtitleAlpha:",
	    "v32@0:8d16d24", (IMP)profile_clock_alpha);
	install(ProfileClockRect, "SBDashBoardWallpaperProvider", false, "updateSalientContentRectangle:",
	    "v48@0:8{CGRect={CGPoint=dd}{CGSize=dd}}16", (IMP)profile_clock_rect);
}
