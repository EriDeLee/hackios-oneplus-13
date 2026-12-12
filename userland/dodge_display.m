/* 23G90, V57. Rendering stays at 1440 x 3168, four pixels per point.
 * Only the status-bar layout and two kinds of artwork need a fallback. */
#import <Foundation/Foundation.h>
#import <CoreGraphics/CoreGraphics.h>
#include <mach-o/dyld.h>
#include <objc/runtime.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/sysctl.h>

@protocol DodgeScreen <NSObject>
- (BOOL)_isEmbeddedScreen;
- (CGFloat)_scale;
@end

@protocol DodgeLeaf <NSObject>
- (NSString *)leafIdentifier;
@end

/* The first three doubles go to ISImageDescriptor's initWithSize:scale:.
 * Preserve both the point size and the final field of SBIconImageInfo. */
typedef struct { CGSize size; CGFloat scale, inset; } IconInfo;
typedef Class (*Provider)(id, SEL, id<DodgeScreen>, id);
typedef CGImageRef (*Logo)(id, SEL, const char *, int, int);
typedef id (*Artwork)(id, SEL, IconInfo, id, id, NSUInteger);

enum { SystemBar, AppBar, ProgressLogo, CalendarLayer, CalendarImage, LeafLayer, LeafImage, Count };
static IMP original[Count];
static bool springboard, backboard;

static void
note_once(unsigned slot, const char *what)
{
	static unsigned sent[Count];
	if (__atomic_exchange_n(&sent[slot], 1, __ATOMIC_RELAXED)) return;
	char line[160];
	snprintf(line, sizeof(line), "dodge-display: %s %s", getprogname(), what);
	sysctlbyname("kern.annibale.say", NULL, NULL, line, strlen(line) + 1);
}

/* In 23G90 a nil result here selects the red rdar:45025538 provider.
 * The fixed-notch table has no 1440-pixel entry. Use the system's compact
 * split layout (up to 402 points) only when the normal selection failed. */
static Class
provider(unsigned slot, id self, SEL cmd, id<DodgeScreen> screen, id info)
{
	Class result = ((Provider)original[slot])(self, cmd, screen, info);
	if (result || ![screen respondsToSelector:@selector(_isEmbeddedScreen)] ||
	    ![screen respondsToSelector:@selector(_scale)] ||
	    ![screen _isEmbeddedScreen] || [screen _scale] != 4) return result;
	const char *name = slot == SystemBar ? "STUIStatusBarVisualProvider_DynamicSplitMedium" :
	    "_UIStatusBarVisualProvider_DynamicSplitMedium";
	result = objc_lookUpClass(name);
	if (result) note_once(slot, name);
	return result;
}

static Class system_bar(id self, SEL cmd, id<DodgeScreen> screen, id info)
{
	return provider(SystemBar, self, cmd, screen, info);
}

static Class app_bar(id self, SEL cmd, id<DodgeScreen> screen, id info)
{
	return provider(AppBar, self, cmd, screen, info);
}

static CGImageRef
logo(id self, SEL cmd, const char *name, int scale, int height)
{
	/* ProgressUI constructs literal @Nx PNG paths. The V57 bundle ends at
	 * @3x; let ProgressUI handle suffixes, decoding and image ownership. */
	if (scale == 4 && name && (!strcmp(name, "apple-logo") || !strcmp(name, "apple-logo-black"))) {
		scale = 3;
		note_once(ProgressLogo, "ProgressUI logo: V57 @3x");
	}
	return ((Logo)original[ProgressLogo])(self, cmd, name, scale, height);
}

static id
artwork(unsigned slot, id self, SEL cmd, IconInfo info, id traits, id context, NSUInteger options)
{
	if (info.scale == 4) {
		bool calendar = slot == CalendarLayer || slot == CalendarImage;
		NSString *leaf = !calendar && [(id<DodgeLeaf>)self respondsToSelector:@selector(leafIdentifier)] ?
		    [(id<DodgeLeaf>)self leafIdentifier] : nil;
		if (calendar || ([leaf isKindOfClass:[NSString class]] &&
		    [leaf hasPrefix:@"com.apple.application-icon.clock.base"])) {
			info.scale = 3;
			note_once(slot, calendar ? "Calendar art: V57 @3x" : "Clock face: V57 @3x");
		}
	}
	return ((Artwork)original[slot])(self, cmd, info, traits, context, options);
}

#define ART_ENTRY(fn, slot) \
	static id fn(id obj, SEL cmd, IconInfo info, id traits, id context, NSUInteger options) \
	{ return artwork(slot, obj, cmd, info, traits, context, options); }
ART_ENTRY(calendar_layer, CalendarLayer)
ART_ENTRY(calendar_image, CalendarImage)
ART_ENTRY(leaf_layer, LeafLayer)
ART_ENTRY(leaf_image, LeafImage)
#undef ART_ENTRY

static void
install(unsigned slot, const char *name, bool class_method, const char *selector,
    const char *signature, IMP replacement)
{
	if (original[slot]) return;
	Class cls = objc_lookUpClass(name);
	if (!cls) return;
	if (class_method) cls = object_getClass(cls);
	SEL sel = sel_registerName(selector);
	Method method = class_getInstanceMethod(cls, sel);
	/* Do not replace an inherited method or guess an ABI on a different build. */
	if (!method || method == class_getInstanceMethod(class_getSuperclass(cls), sel)) return;
	const char *type = method_getTypeEncoding(method);
	if (!type || strcmp(type, signature)) return;
	original[slot] = method_getImplementation(method);
	method_setImplementation(method, replacement);
}

static void
image_added(const struct mach_header *header, intptr_t slide)
{
	(void)header;
	(void)slide;
	if (backboard) {
		install(ProgressLogo, "PUIProgressWindow", false, "_createImageWithName:scale:displayHeight:",
		    "^{CGImage=}32@0:8r*16i24i28", (IMP)logo);
		return;
	}
	const char *bar = "visualProviderSubclassForScreen:visualProviderInfo:";
	install(AppBar, "_UIStatusBarVisualProvider_iOS", true, bar, "#32@0:8@16@24", (IMP)app_bar);
	if (!springboard) return;
	install(SystemBar, "STUIStatusBarVisualProvider_iOS", true, bar, "#32@0:8@16@24", (IMP)system_bar);
	const char *layer = "makeIconLayerWithInfo:traitCollection:context:options:";
	const char *image = "makeIconImageWithInfo:traitCollection:context:options:";
	const char *signature = "@72@0:8{SBIconImageInfo={CGSize=dd}dd}16@48@56Q64";
	install(CalendarLayer, "SBHCalendarApplicationIcon", false, layer, signature, (IMP)calendar_layer);
	install(CalendarImage, "SBHCalendarApplicationIcon", false, image, signature, (IMP)calendar_image);
	install(LeafLayer, "SBLeafIcon", false, layer, signature, (IMP)leaf_layer);
	install(LeafImage, "SBLeafIcon", false, image, signature, (IMP)leaf_image);
}

__attribute__((constructor)) static void
dodge_display_start(void)
{
	const char *name = getprogname();
	if (!name) return;
	char args[1024] = "";
	size_t size = sizeof(args);
	if (sysctlbyname("kern.bootargs", args, &size, NULL, 0)) return;
	args[sizeof(args) - 1] = 0;
	const char *key = "dodge_ui_scale=4";
	const char *arg = strstr(args, key);
	if (!arg || (arg != args && arg[-1] != ' ') ||
	    (arg[strlen(key)] && arg[strlen(key)] != ' ')) return;
	springboard = !strcmp(name, "SpringBoard");
	backboard = !strcmp(name, "backboardd");
	_dyld_register_func_for_add_image(image_added);
}
