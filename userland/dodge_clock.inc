/* SpringBoardFoundation 23G90 creates a new subtitle formatter and asks
 * Foundation for a date pattern on every update. Only the pattern can be
 * shared. Leave the clock, time zone, calendar, text and layout to iOS. */
typedef NSString *(*DateTemplate)(id, SEL, NSString *, NSUInteger, NSLocale *);
typedef struct {
	NSLocale *locale;
	NSString *pattern;
	double created;
	unsigned generation, pull;
	bool confirmed;
} DateRule;

typedef struct {
	PanelSlice subtitle, alternate, pattern;
	unsigned pull, compared, mismatch, reused;
	bool in_subtitle, in_alternate, in_pattern;
} DateProbe;

static DateRule date_rules[2];
static DateProbe *date_probe;
static unsigned date_pull, date_generation;
static bool date_observing, date_disabled;

static bool
date_watch_changes(void)
{
	if (date_disabled) return false;
	if (date_observing) return true;
	NSNotificationCenter *center = [NSNotificationCenter defaultCenter];
	for (NSString *name in @[NSCurrentLocaleDidChangeNotification, NSSystemTimeZoneDidChangeNotification,
	    NSCalendarDayChangedNotification]) {
		/* The center owns these three process-lifetime observers. A
		 * notification on a worker must not touch the main-thread slots. */
		id token = [center addObserverForName:name object:nil queue:nil usingBlock:^(NSNotification *note) {
			(void)note;
			__atomic_fetch_add(&date_generation, 1u, __ATOMIC_RELEASE);
		}];
		if (!token) {
			date_disabled = true;
			return false;
		}
	}
	date_observing = true;
	return true;
}

static NSString *
date_pattern(id cls, SEL cmd, NSString *format, NSUInteger options, NSLocale *locale)
{
	DateTemplate native = (DateTemplate)original[DateTemplateLookup];
	DateProbe *probe = pthread_main_np() ? date_probe : NULL;
	if (!probe || !probe->in_subtitle || probe->in_alternate || probe->in_pattern ||
	    cls != objc_lookUpClass("NSDateFormatter") || options || !locale ||
	    ![format isKindOfClass:[NSString class]]) return native(cls, cmd, format, options, locale);
	unsigned index = [format isEqualToString:@"EEEMMMd"] ? 0 : [format isEqualToString:@"EEEEMMMMd"] ? 1 : 2;
	if (index > 1) return native(cls, cmd, format, options, locale);
	probe->in_pattern = true;
	double start = CACurrentMediaTime();
	@try {
		if (!date_watch_changes()) return native(cls, cmd, format, options, locale);
		unsigned generation = __atomic_load_n(&date_generation, __ATOMIC_ACQUIRE);
		if (locale != [NSLocale currentLocale] || locale == [NSLocale autoupdatingCurrentLocale])
			return native(cls, cmd, format, options, locale);
		DateRule *rule = &date_rules[index];
		bool match = rule->pattern && rule->locale == locale && rule->generation == generation &&
		    start >= rule->created && start - rule->created < 10.0;
		if (match && rule->confirmed && reuse_date && rule->pull != probe->pull &&
		    generation == __atomic_load_n(&date_generation, __ATOMIC_ACQUIRE)) {
			probe->reused++;
			return [[rule->pattern retain] autorelease];
		}
		NSString *actual = native(cls, cmd, format, options, locale);
		if (generation != __atomic_load_n(&date_generation, __ATOMIC_ACQUIRE)) return actual;
		if (!actual.length || actual.length > 128) {
			date_disabled = true;
			return actual;
		}
		if (!match) {
			[rule->pattern release];
			[rule->locale release];
			*rule = (DateRule){[locale retain], [actual copy], start, generation, probe->pull, false};
		} else {
			probe->compared++;
			if (![rule->pattern isEqualToString:actual]) {
				probe->mismatch++;
				date_disabled = true;
			} else if (rule->pull != probe->pull && !rule->confirmed) {
				/* Two native results on distinct openings before the
				 * first reuse. Ordinary diagnostics only compare. */
				rule->pull = probe->pull;
				rule->confirmed = true;
			}
		}
		return actual;
	} @finally {
		probe->in_pattern = false;
		if (profile_grids) panel_add(&probe->pattern, start);
	}
}

static void
date_subtitle(id obj, SEL cmd)
{
	TodayAction native = (TodayAction)original[DateSubtitle];
	DateProbe *probe = pthread_main_np() ? date_probe : NULL;
	if (!probe) {
		native(obj, cmd);
		return;
	}
	if (probe->in_subtitle || object_getClass(obj) != objc_lookUpClass("SBFLockScreenDateSubtitleDateView")) {
		date_probe = NULL;
		@try {
			native(obj, cmd);
		} @finally {
			date_probe = probe;
		}
		return;
	}
	double start = profile_grids ? CACurrentMediaTime() : 0;
	probe->in_subtitle = true;
	@try {
		native(obj, cmd);
	} @finally {
		probe->in_subtitle = false;
		if (start) panel_add(&probe->subtitle, start);
	}
}

static id
date_alternate(id obj, SEL cmd)
{
	id (*native)(id, SEL) = (id (*)(id, SEL))original[DateAlternate];
	DateProbe *probe = pthread_main_np() ? date_probe : NULL;
	if (!probe || !probe->in_subtitle || probe->in_alternate) return native(obj, cmd);
	double start = profile_grids ? CACurrentMediaTime() : 0;
	probe->in_alternate = true;
	@try {
		return native(obj, cmd);
	} @finally {
		probe->in_alternate = false;
		if (start) panel_add(&probe->alternate, start);
	}
}

static void
report_date(const DateProbe *p, double start)
{
	if (p->pull > 64 || start >= 1200) return;
	char line[176];
	int n = snprintf(line, sizeof(line), "dodge: date v1 %.0f %u %u %.0f %u %.0f %u %.0f %u %u %u",
	    start * 1e6, p->pull, p->subtitle.calls, p->subtitle.seconds * 1e6,
	    p->alternate.calls, p->alternate.seconds * 1e6, p->pattern.calls, p->pattern.seconds * 1e6,
	    p->compared, p->mismatch, p->reused);
	if (n > 0 && (size_t)n < sizeof(line))
		sysctlbyname("kern.annibale.say", NULL, NULL, line, (size_t)n + 1);
}

static void
install_date_patterns(void)
{
	if (original[DateTemplateLookup]) return;
	install(DateSubtitle, "SBFLockScreenDateSubtitleDateView", false,
	    "_updateDateLabelForCompact", "v16@0:8", (IMP)date_subtitle);
	install(DateAlternate, "SBFLockScreenAlternateDateLabel", false,
	    "_alternateDateString", "@16@0:8", (IMP)date_alternate);
	if (original[DateSubtitle] && original[DateAlternate] && original[ProfileCover])
		install(DateTemplateLookup, "NSDateFormatter", true, "dateFormatFromTemplate:options:locale:",
		    "@40@0:8@16Q24@32", (IMP)date_pattern);
}
