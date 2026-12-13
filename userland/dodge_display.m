/* 23G90, V57 artwork on a 1440 x 3168 OnePlus 13, four pixels per point. */
#import <Foundation/Foundation.h>
#import <CoreGraphics/CoreGraphics.h>
#import <QuartzCore/QuartzCore.h>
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
@end

@protocol DodgeBar <NSObject>
- (CALayer *)layer;
- (CGRect)bounds;
@end

@protocol DodgeWorkspace <NSObject>
+ (id)sharedInstanceIfExists;
- (id)suppressSystemApertureCompletelyWithReason:(NSString *)reason;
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
    IslandScene, IslandHidden, SystemLayout, AppLayout, Count };
static IMP original[Count];
static bool springboard, backboard, suppress, ready;
static unsigned shift = 10;

static void
note_once(unsigned slot, const char *what)
{
	static unsigned sent[Count];
	if (__atomic_exchange_n(&sent[slot], 1, __ATOMIC_RELAXED)) return;
	char line[160];
	snprintf(line, sizeof(line), "dodge-display: %s %s", getprogname(), what);
	sysctlbyname("kern.annibale.say", NULL, NULL, line, strlen(line) + 1);
}

/* R18: keep the original provider choice. Only a missing 1440px match
 * needs a fallback. The stock scene must exist before workspace startup. */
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

/* The .402 exclusion is 76 x 160 px. R18 placed the status text at
 * y=41 px. Translate the rendered row to y=81, leaving all safe-area
 * calculations, indicator widths and status-bar input regions to UIKit. */
static void
layout_bar(unsigned slot, id<DodgeBar> bar, SEL cmd)
{
	((void (*)(id, SEL))original[slot])(bar, cmd);
	if (!shift || (springboard && !ready)) return;
	CALayer *layer = [bar layer];
	CGSize size = [bar bounds].size;
	if (!layer) return;
	CATransform3D offset = CATransform3DMakeTranslation(0, shift, 0);
	bool portrait = size.width == 360 && size.height >= 19 && size.height <= 65;
	CATransform3D current = layer.sublayerTransform;
	if (portrait ? !CATransform3DIsIdentity(current) : !CATransform3DEqualToTransform(current, offset)) return;
	[CATransaction begin];
	[CATransaction setDisableActions:YES];
	layer.sublayerTransform = portrait ? offset : CATransform3DIdentity;
	[CATransaction commit];
	if (portrait) note_once(slot, slot == SystemLayout ? "system single hole 76x160" : "app single hole 76x160");
}

static void system_layout(id self, SEL cmd) { layout_bar(SystemLayout, self, cmd); }
static void app_layout(id self, SEL cmd) { layout_bar(AppLayout, self, cmd); }

/* Retain a native suppression assertion only after the main workspace
 * exists. Do not skip either scene or replace SBApplication capabilities. */
static id suppression;
static void
after_workspace(id<DodgeWorkspace> controller, unsigned attempt)
{
	Class<DodgeWorkspace> cls = (Class<DodgeWorkspace>)objc_lookUpClass("SBMainWorkspace");
	if (!cls || !class_getClassMethod(cls, @selector(sharedInstanceIfExists)) || ![cls sharedInstanceIfExists]) {
		if (attempt < 80) dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 500 * NSEC_PER_MSEC),
		    dispatch_get_main_queue(), ^{ after_workspace(controller, attempt + 1); });
		return;
	}
	ready = true;
	if (!suppress || suppression) return;
	SEL sel = @selector(suppressSystemApertureCompletelyWithReason:);
	Method method = class_getInstanceMethod(object_getClass(controller), sel);
	if (!method || strcmp(method_getTypeEncoding(method), "@24@0:8@16")) return;
	suppression = [[controller suppressSystemApertureCompletelyWithReason:@"OnePlus13SingleHole"] retain];
	if (suppression) note_once(IslandHidden, "aperture suppressed after workspace");
}

static void single_hole_scene(id self, SEL cmd, id config)
{
	((void (*)(id, SEL, id))original[IslandScene])(self, cmd, config);
	note_once(IslandScene, "native aperture scene created");
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC), dispatch_get_main_queue(),
	    ^{ after_workspace(self, 0); });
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
	install(AppLayout, "_UIStatusBar", false, "layoutSubviews", "v16@0:8", (IMP)app_layout);
	if (!springboard) return;
	install(SystemBar, "STUIStatusBarVisualProvider_iOS", true, bar, "#32@0:8@16@24", (IMP)system_bar);
	install(SystemLayout, "STUIStatusBar", false, "layoutSubviews", "v16@0:8", (IMP)system_layout);
	install(IslandScene, "SBSystemApertureController", false, "createHighLevelWindowSceneWithDisplayConfiguration:",
	    "v24@0:8@16", (IMP)single_hole_scene);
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
	suppress = !strstr(args, "dodge_keep_aperture=1");
	const char *dy = strstr(args, "dodge_status_y=");
	if (dy) {
		unsigned value = (unsigned)strtoul(dy + strlen("dodge_status_y="), NULL, 10);
		if (value <= 16) shift = value;
	}
	_dyld_register_func_for_add_image(image_added);
}
