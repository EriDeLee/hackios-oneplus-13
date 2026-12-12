/* 23G90, V57 artwork on a 1440 x 3168 OnePlus 13, four pixels per point. */
#import <Foundation/Foundation.h>
#import <CoreGraphics/CoreGraphics.h>
#include <dispatch/dispatch.h>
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
- (CGRect)nativeBounds;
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

enum { SystemBar, AppBar, ProgressLogo, CalendarLayer, CalendarImage, LeafLayer, LeafImage,
    IslandDevice, IslandScene, IslandCurtain, IslandActivity, IslandBanner, Count };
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

/* OxygenOS .402, android_framework_res_overlay.display.product.23893:
 * config_mainBuiltInDisplayCutout is x ±38, y 0..160 in panel pixels.
 * This is an exclusion rectangle. The panel already has the actual hole. */
enum { PanelWidth = 1440, PanelHeight = 3168, Scale = 4, CutoutWidth = 76, BarHeight = 160 };
typedef struct { CGFloat top, leading, bottom, trailing; } BarInsets;
typedef BarInsets (*InsetsMethod)(id, SEL, CGFloat, BOOL);

static struct bar_profile {
	dispatch_once_t once;
	const char *base, *name;
	Class cls;
	InsetsMethod insets;
} bars[] = {
	[SystemBar] = { .base = "STUIStatusBarVisualProvider_Split1080_Wide", .name = "DodgeSystemBar" },
	[AppBar] = { .base = "_UIStatusBarVisualProvider_Split1080_Wide", .name = "DodgeApplicationBar" }
};

static CGFloat bar_height(id self, SEL cmd) { (void)self; (void)cmd; return (CGFloat)BarHeight / Scale; }
static CGFloat bar_scale(id self, SEL cmd) { (void)self; (void)cmd; return Scale; }
static CGFloat bar_width(id self, SEL cmd) { (void)self; (void)cmd; return PanelWidth; }
static CGSize cutout_size(id self, SEL cmd)
{
	return (CGSize){ (CGFloat)CutoutWidth / Scale, bar_height(self, cmd) };
}

static CGRect cutout_rect(id self, SEL cmd)
{
	return (CGRect){ { (CGFloat)(PanelWidth - CutoutWidth) / (2 * Scale), 0 }, cutout_size(self, cmd) };
}

/* FixedSplit normally centres the left and right groups halfway to a wide
 * notch. A single round hole would put them almost a quarter-screen in. */
static CGFloat bar_group_center(id self, SEL cmd)
{
	(void)self; (void)cmd;
	return 54;
}

static BarInsets bar_insets(unsigned slot, id self, SEL cmd, CGFloat center, BOOL trailing)
{
	/* Keep Apple's width calculation for the battery, signal and Wi-Fi
	 * group. Centre its 20 pt row within the portrait exclusion height. */
	BarInsets edges = bars[slot].insets(self, cmd, center, trailing);
	edges.top = edges.bottom = (bar_height(self, cmd) - 20) / 2;
	return edges;
}

static BarInsets system_insets(id self, SEL cmd, CGFloat center, BOOL trailing)
{
	return bar_insets(SystemBar, self, cmd, center, trailing);
}

static BarInsets app_insets(id self, SEL cmd, CGFloat center, BOOL trailing)
{
	return bar_insets(AppBar, self, cmd, center, trailing);
}

/* Specialise the fixed layout for the internal screen only. Verify the
 * inherited ABI before adding overrides; never change the stock classes. */
static void
make_bar(void *context)
{
	struct bar_profile *bar = context;
	Class base = objc_lookUpClass(bar->base);
	if (!base) return;
	const struct { bool meta; const char *sel, *type; IMP fn; } methods[] = {
		{ true, "height", "d16@0:8", (IMP)bar_height },
		{ true, "referenceScreenScale", "d16@0:8", (IMP)bar_scale },
		{ true, "nativeDisplayWidth", "d16@0:8", (IMP)bar_width },
		{ true, "notchSize", "{CGSize=dd}16@0:8", (IMP)cutout_size },
		{ false, "notchRect", "{CGRect={CGPoint=dd}{CGSize=dd}}16@0:8", (IMP)cutout_rect },
		{ false, "leadingCenteringEdgeInset", "d16@0:8", (IMP)bar_group_center },
		{ false, "trailingCenteringEdgeInset", "d16@0:8", (IMP)bar_group_center },
		{ false, "_edgeInsetsFromCenteringEdgeInset:trailing:",
		    "{NSDirectionalEdgeInsets=dddd}28@0:8d16B24", (IMP)(bar == &bars[SystemBar] ? system_insets : app_insets) },
	};
	Class cls = objc_allocateClassPair(base, bar->name, 0);
	if (!cls) return;
	for (size_t i = 0; i < sizeof(methods) / sizeof(methods[0]); i++) {
		SEL sel = sel_registerName(methods[i].sel);
		Method m = class_getInstanceMethod(methods[i].meta ? object_getClass(base) : base, sel);
		const char *type = m ? method_getTypeEncoding(m) : NULL;
		if (!type || strcmp(type, methods[i].type) ||
		    !class_addMethod(methods[i].meta ? object_getClass(cls) : cls, sel, methods[i].fn, type)) {
			objc_disposeClassPair(cls);
			return;
		}
		if (methods[i].fn == (IMP)system_insets || methods[i].fn == (IMP)app_insets)
			bar->insets = (InsetsMethod)method_getImplementation(m);
	}
	bar->cls = cls;
	objc_registerClassPair(cls);
}

static Class
provider(unsigned slot, id self, SEL cmd, id<DodgeScreen> screen, id info)
{
	Class result = ((Provider)original[slot])(self, cmd, screen, info);
	if (![screen respondsToSelector:@selector(_isEmbeddedScreen)] ||
	    ![screen respondsToSelector:@selector(_scale)] ||
	    ![screen respondsToSelector:@selector(nativeBounds)] ||
	    ![screen _isEmbeddedScreen] || [screen _scale] != 4) return result;
	CGSize pixels = [screen nativeBounds].size;
	if (pixels.width != PanelWidth || pixels.height != PanelHeight) return result;
	struct bar_profile *bar = &bars[slot];
	dispatch_once_f(&bar->once, bar, make_bar);
	if (bar->cls) {
		note_once(slot, slot == SystemBar ? "system single hole 76x160" : "app single hole 76x160");
		return bar->cls;
	}
	note_once(slot, "single-hole provider unavailable");
	return result ?: objc_lookUpClass(bar->base);
}

static Class system_bar(id self, SEL cmd, id<DodgeScreen> screen, id info)
{
	return provider(SystemBar, self, cmd, screen, info);
}

static Class app_bar(id self, SEL cmd, id<DodgeScreen> screen, id info)
{
	return provider(AppBar, self, cmd, screen, info);
}

/* 23G90 creates these two main-display scenes independently of the bar
 * provider. Both creation methods normally return early on a non-island
 * phone. Keep Live Activities on their banner path. */
static BOOL no_island(id self, SEL cmd)
{
	(void)self; (void)cmd;
	return NO;
}

static BOOL use_banner(id self, SEL cmd, id item)
{
	(void)item;
	return no_island(self, cmd);
}

static void single_hole_scene(id self, SEL cmd, id config)
{
	(void)self; (void)config;
	bool main = cmd == sel_registerName("createHighLevelWindowSceneWithDisplayConfiguration:");
	note_once(main ? IslandScene : IslandCurtain, main ? "no island scene" : "no island curtain");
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
	install(IslandDevice, "SBApplication", true, "_deviceHasDynamicIsland", "B16@0:8", (IMP)no_island);
	install(IslandScene, "SBSystemApertureController", false, "createHighLevelWindowSceneWithDisplayConfiguration:",
	    "v24@0:8@16", (IMP)single_hole_scene);
	install(IslandCurtain, "SBSystemApertureController", false, "createSuperHighLevelCurtainWindowSceneWithDisplayConfiguration:",
	    "v24@0:8@16", (IMP)single_hole_scene);
	install(IslandActivity, "SBActivityBannerObserver", false, "_shouldShowSystemApertureUIForActivityItem:",
	    "B24@0:8@16", (IMP)use_banner);
	install(IslandBanner, "SBActivityBannerViewController", false, "_shouldShowSystemApertureUI",
	    "B16@0:8", (IMP)no_island);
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
