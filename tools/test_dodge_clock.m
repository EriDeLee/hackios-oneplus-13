/* Foundation-only host check. No changes to the system formatter class. */
#import <Foundation/Foundation.h>
#include <objc/runtime.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdio.h>
#include <sys/sysctl.h>

typedef struct { unsigned calls; double seconds; } PanelSlice;
typedef void (*TodayAction)(id, SEL);
enum { DateTemplateLookup, DateSubtitle, DateAlternate, ProfileCover, Count };
static IMP original[Count];
static bool profile_grids = true, reuse_date;
static double now = 1;
static double CACurrentMediaTime(void) { return now; }
static void panel_add(PanelSlice *p, double start) { p->calls++; p->seconds += now - start; }
#define install(...) ((void)0)
#define today_method(...) false
#include "../userland/dodge_clock.inc"

static unsigned generated;
static bool mismatch;

static NSString *
generate(id cls, SEL cmd, NSString *format, NSUInteger options, NSLocale *locale)
{
	(void)cls;
	(void)cmd;
	generated++;
	if (mismatch) return @"changed";
	return [NSDateFormatter dateFormatFromTemplate:format options:options locale:locale];
}

static NSString *
pattern(NSString *format, NSLocale *locale)
{
	return date_pattern([NSDateFormatter class], @selector(dateFormatFromTemplate:options:locale:),
	    format, 0, locale);
}

#define CHECK(x) do { if (!(x)) return __LINE__; } while (0)

static NSDateFormatter *reference;
static unsigned lunar_native_calls;
static NSString *
alternate(id obj, SEL cmd)
{
	(void)obj;
	(void)cmd;
	lunar_native_calls++;
	return mismatch ? @"changed" : [reference stringFromDate:[NSDate date]];
}

static int
check_alternate(void)
{
	NSLocale *locale = [[[NSLocale alloc] initWithLocaleIdentifier:@"zh_CN@calendar=chinese"] autorelease];
	NSTimeZone *zone = [NSTimeZone defaultTimeZone];
	reference = [[[NSDateFormatter alloc] init] autorelease];
	reference.calendar = [NSCalendar calendarWithIdentifier:NSCalendarIdentifierChinese];
	reference.locale = locale;
	reference.dateStyle = NSDateFormatterMediumStyle;
	[reference setLocalizedDateFormatFromTemplate:@"UMMMd"];
	DateProbe p = {.pull = 1};
	reuse_date = true;
#define LUNAR() lunar_string(nil, NULL, alternate, locale, zone, date_generation, &p)
	for (unsigned n = 0; n < 2; n++)
		CHECK([LUNAR() isEqualToString:[reference stringFromDate:[NSDate date]]]);
	CHECK(!lunar.confirmed && p.lunar_checks == 2 && !p.lunar_hits);
	p.pull++;
	CHECK(LUNAR() && lunar.confirmed && lunar_native_calls == 3);
	p.pull++;
	CHECK([LUNAR() isEqualToString:[reference stringFromDate:[NSDate date]]] && p.lunar_hits == 1 && lunar_native_calls == 3);
	now += 10;
	CHECK(LUNAR() && !lunar.confirmed && lunar_native_calls == 4);
	p.pull++;
	CHECK(LUNAR() && lunar.confirmed && lunar_native_calls == 5);
	[[NSNotificationCenter defaultCenter] postNotificationName:NSCalendarDayChangedNotification object:nil];
	CHECK(LUNAR() && !lunar.confirmed && lunar_native_calls == 6);
	mismatch = true;
	CHECK([LUNAR() isEqualToString:@"changed"] && lunar_disabled && p.lunar_failures == 1);
	mismatch = false;
	CHECK(LUNAR() && lunar_native_calls == 8 && p.lunar_hits == 1);
#undef LUNAR
	return 0;
}

static int
check(void)
{
	(void)date_subtitle;
	(void)date_alternate;
	(void)report_date;
	(void)install_date_patterns;
	CHECK(date_watch_changes());
	int failure = check_alternate();
	if (failure) return failure;
	reuse_date = false;
	original[DateTemplateLookup] = (IMP)generate;
	NSLocale *locale = [NSLocale currentLocale];
	NSString *format = @"EEEEMMMMd";
	NSString *expected = [NSDateFormatter dateFormatFromTemplate:format options:0 locale:locale];
	CHECK(expected.length && [pattern(format, locale) isEqualToString:expected] && generated == 1);
	DateProbe local = {.in_subtitle = true, .pull = ++date_pull};
	date_probe = &local;
	for (unsigned n = 0; n < 3; n++)
		CHECK([pattern(format, locale) isEqualToString:expected]);
	CHECK(generated == 4 && local.compared == 2 && !date_rules[1].confirmed);
	local.pull = ++date_pull;
	CHECK([pattern(format, locale) isEqualToString:expected] && date_rules[1].confirmed);
	local.pull = ++date_pull;
	CHECK([pattern(format, locale) isEqualToString:expected] && !local.reused && generated == 6);
	reuse_date = true;
	@autoreleasepool {
		CHECK([pattern(format, locale) isEqualToString:expected] && local.reused == 1 && generated == 6);
	}
	local.in_alternate = true;
	(void)pattern(format, locale);
	local.in_alternate = false;
	(void)pattern(@"UMMMd", locale);
	(void)pattern(format, [NSLocale autoupdatingCurrentLocale]);
	(void)pattern(@"EEEMMMd", locale);
	CHECK(generated == 10 && local.reused == 1 && !date_rules[0].confirmed);
	now += 10;
	CHECK([pattern(format, locale) isEqualToString:expected] && generated == 11 && !date_rules[1].confirmed);
	for (NSString *name in @[NSCalendarDayChangedNotification, NSSystemTimeZoneDidChangeNotification,
	    NSCurrentLocaleDidChangeNotification]) {
		local.pull = ++date_pull;
		(void)pattern(format, locale);
		CHECK(date_rules[1].confirmed);
		[[NSNotificationCenter defaultCenter] postNotificationName:name object:nil];
		local.pull = ++date_pull;
		locale = [NSLocale currentLocale];
		(void)pattern(format, locale);
		CHECK(!date_rules[1].confirmed && local.reused == 1);
	}
	mismatch = true;
	CHECK([pattern(format, locale) isEqualToString:@"changed"] && date_disabled && local.mismatch == 1);
	mismatch = false;
	local.pull = ++date_pull;
	(void)pattern(format, locale);
	CHECK(local.reused == 1 && generated == 19);
	date_probe = NULL;
	return 0;
}

int
main(void)
{
	@autoreleasepool {
		int line = check();
		if (line) fprintf(stderr, "date pattern check failed at line %d\n", line);
		else puts("Cover Sheet: native patterns, lunar formatter, separate pulls, expiry, invalidation and mismatch passed");
		return line;
	}
}
