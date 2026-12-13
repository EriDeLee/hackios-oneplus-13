/* 23G90, motion profile only. Attribute synchronous work inside the
 * original presentation call. Timings are inclusive and can overlap. */
typedef struct {
	unsigned calls;
	double seconds;
} PanelSlice;

typedef struct {
	bool cover;
	PanelSlice bar, header, provider, page, transition, batch, appearance, clock, element, footer;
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
		snprintf(line, sizeof(line), "dodge: panel cover %.0f bar %u/%.0f appearance %u/%.0f "
		    "clock %u/%.0f element %u/%.0f footer %u/%.0f", start * 1e6,
		    SLICE(bar), SLICE(appearance), SLICE(clock), SLICE(element), SLICE(footer));
	} else {
		snprintf(line, sizeof(line), "dodge: panel control %.0f bar %u/%.0f header %u/%.0f "
		    "provider %u/%.0f page %u/%.0f transition %u/%.0f batch %u/%.0f", start * 1e6,
		    SLICE(bar), SLICE(header), SLICE(provider), SLICE(page), SLICE(transition), SLICE(batch));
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

#define PANEL_ENTRY(name, slot, field) \
	static void name(id obj, SEL cmd) { PANEL_TIME(field, ((TodayAction)original[slot])(obj, cmd)); }
PANEL_ENTRY(profile_header, ProfileHeader, header)
PANEL_ENTRY(profile_provider, ProfileProvider, provider)
PANEL_ENTRY(profile_clock, ProfileClock, clock)
PANEL_ENTRY(profile_clock_element, ProfileClockElement, element)
PANEL_ENTRY(profile_footer, ProfileFooter, footer)
#undef PANEL_ENTRY
#undef PANEL_TIME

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
}
