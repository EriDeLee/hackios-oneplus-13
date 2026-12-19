/* SpringBoardFoundation 23G90 creates a new subtitle formatter and asks
 * Foundation for a date pattern on every update. Keep formatting rules
 * only. Leave the clock, date, time zone, language and layout to iOS. */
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
	unsigned pull, compared, mismatch, reused, lunar_hits, lunar_checks, lunar_failures;
	bool in_subtitle, in_alternate, in_pattern;
} DateProbe;

static DateRule date_rules[2];
static DateProbe *date_probe;
static unsigned date_pull, date_generation;
static bool date_observing, date_disabled;

@protocol DodgeAlternateLabel <NSObject>
+ (NSString *)_lunarCalendarIdentifier;
@end
@protocol DodgeCalendarLocale <NSObject>
+ (NSLocale *)localeForCalendarID:(NSString *)identifier;
@end

typedef struct {
	NSDateFormatter *formatter;
	NSLocale *locale;
	NSTimeZone *zone;
	unsigned generation, observed_pull;
	double created;
	bool confirmed;
} LunarRule;
static LunarRule lunar;
static bool lunar_abi, lunar_disabled;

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

/* The 23G90 alternate label uses the system's current date, a calendar
 * chosen by the label, and IntlUtility's locale. Reuse one formatter
 * after matching the native result on two different pulls. No formatted
 * string survives a call. Only SpringBoard's main thread touches the rule. */
static NSString *
lunar_string(id obj, SEL cmd, NSString *(*native)(id, SEL), NSLocale *locale,
    NSTimeZone *zone, unsigned generation, DateProbe *probe)
{
	double now = CACurrentMediaTime();
	if (!locale || !zone || lunar_disabled || date_disabled ||
	    generation != __atomic_load_n(&date_generation, __ATOMIC_ACQUIRE))
		return native(obj, cmd);
	if (!lunar.formatter || generation != lunar.generation || now < lunar.created ||
	    now - lunar.created >= 10 || ![lunar.locale isEqual:locale] || ![lunar.zone isEqual:zone]) {
		NSCalendar *calendar = [[NSCalendar alloc] initWithCalendarIdentifier:NSCalendarIdentifierChinese];
		if (!calendar) return native(obj, cmd);
		NSDateFormatter *formatter = [[NSDateFormatter alloc] init];
		formatter.calendar = calendar;
		[calendar release];
		formatter.locale = locale;
		formatter.dateStyle = NSDateFormatterMediumStyle;
		[formatter setLocalizedDateFormatFromTemplate:@"UMMMd"];
		if (!formatter || ![formatter.timeZone isEqual:zone] ||
		    generation != __atomic_load_n(&date_generation, __ATOMIC_ACQUIRE)) {
			[formatter release];
			return native(obj, cmd);
		}
		[lunar.formatter release];
		[lunar.locale release];
		[lunar.zone release];
		lunar = (LunarRule){formatter, [locale retain], [zone retain], generation, 0, now, false};
	}
	NSString *text = [lunar.formatter stringFromDate:[NSDate date]];
	if (!text.length || text.length > 128 || generation != __atomic_load_n(&date_generation, __ATOMIC_ACQUIRE))
		return native(obj, cmd);
	if (lunar.confirmed && reuse_date && probe->pull != lunar.observed_pull) {
		probe->lunar_hits++;
		return text;
	}
	NSString *actual = native(obj, cmd);
	if (generation == __atomic_load_n(&date_generation, __ATOMIC_ACQUIRE)) {
		probe->lunar_checks++;
		if (![text isEqualToString:actual]) {
			lunar_disabled = true;
			probe->lunar_failures++;
		} else if (!lunar.observed_pull) lunar.observed_pull = probe->pull;
		else if (lunar.observed_pull != probe->pull) {
			lunar.confirmed = true;
			lunar.observed_pull = probe->pull;
		}
	}
	return actual;
}

static id
date_alternate(id obj, SEL cmd)
{
	NSString *(*native)(id, SEL) = (NSString *(*)(id, SEL))original[DateAlternate];
	DateProbe *probe = pthread_main_np() ? date_probe : NULL;
	if (!probe || !probe->in_subtitle || probe->in_alternate) return native(obj, cmd);
	double start = profile_grids ? CACurrentMediaTime() : 0;
	probe->in_alternate = true;
	@try {
		if (reuse_date && lunar_abi && !lunar_disabled &&
		    object_getClass(obj) == objc_lookUpClass("SBFLockScreenAlternateDateLabel") && date_watch_changes()) {
			unsigned generation = __atomic_load_n(&date_generation, __ATOMIC_ACQUIRE);
			Class<DodgeAlternateLabel> label = object_getClass(obj);
			NSString *key = [label _lunarCalendarIdentifier];
			if ([key isEqualToString:NSCalendarIdentifierChinese]) {
				Class<DodgeCalendarLocale> cls = objc_lookUpClass("IntlUtility");
				NSLocale *locale = [cls localeForCalendarID:key];
				return lunar_string(obj, cmd, native, locale, [NSTimeZone defaultTimeZone], generation, probe);
			}
		}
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
	if (p->lunar_checks || p->lunar_hits) {
		n = snprintf(line, sizeof(line), "dodge: lunar v1 %.0f %u %u %u %u",
		    start * 1e6, p->pull, p->lunar_checks, p->lunar_failures, p->lunar_hits);
		if (n > 0 && (size_t)n < sizeof(line))
			sysctlbyname("kern.annibale.say", NULL, NULL, line, (size_t)n + 1);
	}
}

static void
install_date_patterns(void)
{
	if (reuse_date && !lunar_abi) {
		Class label = objc_lookUpClass("SBFLockScreenAlternateDateLabel");
		Class utility = objc_lookUpClass("IntlUtility");
		lunar_abi = label && utility && today_method(object_getClass(label), @selector(_lunarCalendarIdentifier), "@16@0:8") &&
		    today_method(object_getClass(utility), @selector(localeForCalendarID:), "@24@0:8@16");
	}
	if (original[DateTemplateLookup]) return;
	install(DateSubtitle, "SBFLockScreenDateSubtitleDateView", false,
	    "_updateDateLabelForCompact", "v16@0:8", (IMP)date_subtitle);
	install(DateAlternate, "SBFLockScreenAlternateDateLabel", false,
	    "_alternateDateString", "@16@0:8", (IMP)date_alternate);
	if (original[DateSubtitle] && original[DateAlternate] && original[ProfileCover])
		install(DateTemplateLookup, "NSDateFormatter", true, "dateFormatFromTemplate:options:locale:",
		    "@40@0:8@16Q24@32", (IMP)date_pattern);
}
