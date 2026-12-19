/* 23G90 SBAppSwitcherPageView asks its Home wallpaper overlay for style
 * 14. PaperBoard owns the source, cache key, tint, blur and invalidation.
 * Ask its existing provider once at idle. Never return a substitute image,
 * install a live replica, register a wallpaper observer or retain pixels. */
@protocol DodgeHomePoster <NSObject>
- (NSInteger)variant;
- (BOOL)reflectsLock;
@end

@protocol DodgeStyleReader <NSObject>
- (NSInteger)effectiveStyle;
@end

@protocol DodgeBakedSource <NSObject>
- (id)snapshot;
@end

@protocol DodgeSnapshotProvider <NSObject>
- (id<DodgeBakedSource>)snapshotSourceForObserver:(id)reader;
@end

@protocol DodgeHomeSnapshot <NSObject>
- (BOOL)isValid;
@end

/* The synchronous lookup reads only effectiveStyle and traitCollection.
 * It is distinct from registerSnapshotSourceObserver:. */
@interface DodgeSwitcherRequest : NSObject <DodgeStyleReader> {
	UITraitCollection *_traits;
}
- (instancetype)initWithTraits:(UITraitCollection *)traits;
- (UITraitCollection *)traitCollection;
@end

@implementation DodgeSwitcherRequest
- (instancetype)initWithTraits:(UITraitCollection *)traits
{
	if ((self = [super init])) _traits = [traits retain];
	return self;
}
- (UITraitCollection *)traitCollection { return _traits; }
- (NSInteger)effectiveStyle { return 14; }
- (void)dealloc { [_traits release]; [super dealloc]; }
@end

typedef id (*DodgeSourceLookup)(id, SEL, id);
static NSMapTable *home_providers;
static NSHashTable *primed_pixels;
static bool cache_scheduled, cache_running, cache_inputs_ready, cache_detached;
static Ivar home_effect_slot, home_source_slot, effect_source_slot;
static unsigned cache_records, cache_depth;
static struct cache_call {
	uint64_t render;
	unsigned draws, depth;
} *cache_call;

static void
remember_home_provider(id<DodgeHomePoster> controller, id provider)
{
	if (![NSThread isMainThread] || object_getClass(controller) != objc_lookUpClass("PBUIPosterHomeViewController") ||
	    __atomic_load_n(&cache_detached, __ATOMIC_ACQUIRE))
		return;
	id prior = [home_providers objectForKey:controller];
	if (prior && prior != provider) [primed_pixels removeAllObjects];
	if (provider && object_getClass(provider) == objc_lookUpClass("PBUICachedSnapshotEffectProvider") &&
	    [controller variant] == 1) {
		if (!home_providers) home_providers = [[NSMapTable weakToWeakObjectsMapTable] retain];
		if (prior != provider) [home_providers setObject:provider forKey:controller];
	} else [home_providers removeObjectForKey:controller];
}

static id
home_provider(id<DodgeHomePoster> controller, SEL cmd)
{
	id provider = ((id (*)(id, SEL))original[HomeProvider])(controller, cmd);
	remember_home_provider(controller, provider);
	return provider;
}

/* 23G90 installs or refreshes the effect provider during cache setup.
 * Its public getter can initiate a snapshot, so only observe the two
 * objects the original method already connected. Never use fixed offsets. */
static void
home_cache_setup(id controller, SEL cmd)
{
	((TodayAction)original[HomeCacheSetup])(controller, cmd);
	if (![NSThread isMainThread] || object_getClass(controller) != objc_lookUpClass("PBUIPosterHomeViewController"))
		return;
	remember_home_provider(controller, object_getIvar(controller, home_effect_slot));
}

static Ivar
home_object_slot(Class cls, const char *name, const char *encoding)
{
	if (!cls) return NULL;
	Ivar field = class_getInstanceVariable(cls, name);
	const char *type = field ? ivar_getTypeEncoding(field) : NULL;
	if (!type || strcmp(type, encoding)) return NULL;
	size_t off = (size_t)ivar_getOffset(field), size = class_getInstanceSize(cls);
	return off >= sizeof(id) && !(off % sizeof(id)) && off < size && size - off >= sizeof(id) ? field : NULL;
}

static void
snapshot_invalidated(id provider, SEL cmd)
{
	if (![NSThread isMainThread]) {
		/* The weak tables belong to main. An unexpected background
		 * teardown vetoes further prewarming and identity claims. */
		__atomic_store_n(&cache_detached, true, __ATOMIC_RELEASE);
	} else {
		if ([primed_pixels containsObject:provider]) [primed_pixels removeAllObjects];
		for (id owner in [[home_providers keyEnumerator] allObjects]) {
			if ([home_providers objectForKey:owner] == provider) {
				[home_providers removeObjectForKey:owner];
			}
		}
	}
	((TodayAction)original[SnapshotInvalidate])(provider, cmd);
}

static id
snapshot_render(id compositor, SEL cmd, id effect, id image, id *error)
{
	typedef id (*Render)(id, SEL, id, id, id *);
	Render render = (Render)original[SnapshotRender];
	struct cache_call *scope = [NSThread isMainThread] ? cache_call : NULL;
	if (!scope || scope->depth) return render(compositor, cmd, effect, image, error);
	scope->depth++;
	uint64_t start = mach_absolute_time();
	@try {
		return render(compositor, cmd, effect, image, error);
	} @finally {
		scope->render += mach_absolute_time() - start;
		scope->draws++;
		scope->depth--;
	}
}

static id
snapshot_request(id provider, SEL cmd, id<DodgeStyleReader> reader)
{
	DodgeSourceLookup lookup = (DodgeSourceLookup)original[SnapshotRequest];
	if (!profile_grids || ![NSThread isMainThread] || cache_depth || cache_records >= 128 ||
	    !reader || object_getClass(provider) != objc_lookUpClass("PBUICachedSnapshotEffectProvider"))
		return lookup(provider, cmd, reader);
	bool priming = cache_running && object_getClass(reader) == [DodgeSwitcherRequest class];
	if (!priming && object_getClass(reader) != objc_lookUpClass("PBUISnapshotReplicaView"))
		return lookup(provider, cmd, reader);
	NSInteger style = [reader effectiveStyle];
	if (style < 0 || style > 30) return lookup(provider, cmd, reader);

	struct cache_call scope = {0};
	cache_depth++;
	cache_call = &scope;
	uint64_t began = mach_absolute_time();
	id<DodgeBakedSource> result;
	@try {
		result = lookup(provider, cmd, reader);
	} @finally {
		cache_call = NULL;
		cache_depth--;
	}
	uint64_t ended = mach_absolute_time();
	id pixels = object_getClass(result) == objc_lookUpClass("PBUIBakedEffectSnapshotSource") ? [result snapshot] : nil;
	bool valid = pixels != nil;
	bool attached = !__atomic_load_n(&cache_detached, __ATOMIC_ACQUIRE);
	bool same = attached && valid && !priming && style == 14 &&
	    [primed_pixels containsObject:provider] && [primed_pixels containsObject:pixels];
	id owner = priming ? [[home_providers keyEnumerator] nextObject] : nil;
	if (owner && pixels && attached && home_providers.count == 1 &&
	    [home_providers objectForKey:owner] == provider) {
		primed_pixels = [[NSHashTable hashTableWithOptions:NSPointerFunctionsWeakMemory |
		    NSPointerFunctionsObjectPointerPersonality] retain];
		[primed_pixels addObject:provider];
		[primed_pixels addObject:pixels];
	}
	if (ended > began && scope.render <= ended - began && (priming || style == 14 || ended - began >= 24000)) {
		unsigned serial = ++cache_records;
		/* Only scalar timing data is captured by the block. */
		dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
			char line[160];
			int len = snprintf(line, sizeof(line), "dodge: backdrop v1 %u %u %ld %llu %llu %u %llu %u %u",
			    serial, (unsigned)priming, (long)style, (unsigned long long)began, (unsigned long long)ended,
			    scope.draws, (unsigned long long)scope.render, (unsigned)valid, (unsigned)same);
			if (len > 0 && (size_t)len < sizeof(line))
				sysctlbyname("kern.annibale.say", NULL, NULL, line, (size_t)len + 1);
		});
	}
	return result;
}

static const char *
prime_switcher_cache(unsigned generation, unsigned visibility)
{
	if (!cache_inputs_ready || !original[HomeVisibility] || (profile_grids && !original[SnapshotRequest]))
		return "Switcher Home cache skipped: ABI";
	if (!ready || !launch_attempted || generation != home_generation || visibility != visibility_generation ||
	    home_managers.count != 1 || cache_depth || cache_running) return "Switcher Home cache skipped: changed";
	id<DodgeHomeManager> manager = [home_managers anyObject];
	if (![manager isRootFolderContentVisible] || [manager isEditing] || [manager isRootFolderScrolling] ||
	    [manager isShowingOrTransitioningToLeadingCustomView] || [manager isShowingModalInteraction])
		return "Switcher Home cache skipped: busy";
	id<DodgeRootController> controller = [manager rootFolderController];
	if (![controller isKindOfClass:objc_lookUpClass("SBRootFolderController")] || ![controller isViewLoaded])
		return "Switcher Home cache skipped: root";
	id<DodgeHomePages> pages = [controller rootFolderView];
	if (![pages isKindOfClass:objc_lookUpClass("SBRootFolderView")] || !home_pair_active(pages) ||
	    [pages contentVisibility] || [pages isScrolling] || [pages currentPageIndex] != [pages firstIconPageIndex])
		return "Switcher Home cache skipped: page";
	UIWindow *window = [(UIView *)pages window];
	if (!window || window.hidden || !window.windowScene ||
	    window.windowScene.activationState != UISceneActivationStateForegroundActive ||
	    window.bounds.size.width != 360 || window.bounds.size.height != 792)
		return "Switcher Home cache skipped: scene";
	UITraitCollection *traits = window.traitCollection;
	if (!traits || (traits.userInterfaceStyle != UIUserInterfaceStyleLight &&
	    traits.userInterfaceStyle != UIUserInterfaceStyleDark)) return "Switcher Home cache skipped: appearance";
	/* The native getter may initiate a snapshot. Do not call it for
	 * validation or warming; only accept its previously observed result. */
	id<DodgeHomePoster> owner = [[home_providers keyEnumerator] nextObject];
	if (!owner) return "Switcher Home cache skipped: no Home provider";
	if (home_providers.count != 1) return "Switcher Home cache skipped: multiple providers";
	if ([owner reflectsLock] || [owner variant] != 1) return "Switcher Home cache skipped: poster variant";
	id<DodgeSnapshotProvider> provider = [home_providers objectForKey:owner];
	if (!provider || object_getClass(provider) != objc_lookUpClass("PBUICachedSnapshotEffectProvider"))
		return "Switcher Home cache skipped: provider";
	if (original[HomeCacheSetup]) {
		id<DodgeHomeSnapshot> image = object_getIvar(owner, home_source_slot);
		if (!image || object_getClass(image) != objc_lookUpClass("PBUIURLBackedSnapshotSource") ||
		    object_getIvar(owner, home_effect_slot) != provider || object_getIvar(provider, effect_source_slot) != image ||
		    ![image isValid]) return "Switcher Home cache skipped: snapshot not ready";
	}
	uint32_t free_pages = 0;
	size_t n = sizeof(free_pages);
	if (sysctlbyname("kern.memorystatus_available_pages", &free_pages, &n, NULL, 0) ||
	    n != sizeof(free_pages) || free_pages == UINT32_MAX || free_pages < 65536)
		return "Switcher Home cache skipped: memory";
	if ([NSProcessInfo processInfo].thermalState >= NSProcessInfoThermalStateSerious)
		return "Switcher Home cache skipped: thermal";
	if (__atomic_load_n(&cache_detached, __ATOMIC_ACQUIRE) || [home_providers objectForKey:owner] != provider ||
	    generation != home_generation || visibility != visibility_generation)
		return "Switcher Home cache skipped: invalidated";
	DodgeSwitcherRequest *request = [[DodgeSwitcherRequest alloc] initWithTraits:traits];
	if (!request) return "Switcher Home cache skipped: request";
	cache_running = true;
	bool ok = false;
	@try {
		id<DodgeBakedSource> source = [provider snapshotSourceForObserver:request];
		ok = source && object_getClass(source) == objc_lookUpClass("PBUIBakedEffectSnapshotSource") &&
		    [source snapshot] != nil && [home_providers objectForKey:owner] == provider &&
		    !__atomic_load_n(&cache_detached, __ATOMIC_ACQUIRE);
	} @finally {
		cache_running = false;
		[request release];
	}
	return ok ? NULL : "Switcher Home cache skipped: no valid image";
}

static void
schedule_switcher_cache(void)
{
	if (cache_scheduled) return;
	cache_scheduled = true;
	unsigned generation = home_generation, visibility = visibility_generation;
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC), dispatch_get_main_queue(), ^{
		[[NSRunLoop mainRunLoop] performInModes:@[NSDefaultRunLoopMode] block:^{
			@autoreleasepool {
				const char *reason = prime_switcher_cache(generation, visibility);
				if (reason) note_once(SnapshotSkipped, reason);
				else note_once(SnapshotPrimed, "Switcher Home cache requested");
			}
		}];
	});
}

static void
install_switcher_cache(void)
{
	if ((!warm_switcher || cache_inputs_ready) && (!profile_grids || original[SnapshotRequest])) return;
	Class cache = objc_lookUpClass("PBUICachedSnapshotEffectProvider");
	if (!cache || !today_method(cache, @selector(snapshotSourceForObserver:), "@24@0:8@16") ||
	    !today_method(objc_lookUpClass("PBUIBakedEffectSnapshotSource"), @selector(snapshot), "@16@0:8")) return;
	if (warm_switcher && !cache_inputs_ready) {
		Class home = objc_lookUpClass("PBUIPosterHomeViewController");
		if (home && today_method(home, @selector(variant), "q16@0:8") &&
		    today_method(home, @selector(reflectsLock), "B16@0:8")) {
			install(SnapshotInvalidate, "PBUICachedSnapshotEffectProvider", false,
			    "invalidate", "v16@0:8", (IMP)snapshot_invalidated);
			if (original[SnapshotInvalidate])
				install(HomeProvider, "PBUIPosterVariantViewController", false,
				    "snapshotSourceProvider", "@16@0:8", (IMP)home_provider);
			cache_inputs_ready = original[HomeProvider] != NULL;
			Class variant = objc_lookUpClass("PBUIPosterVariantViewController");
			Class source = objc_lookUpClass("PBUIURLBackedSnapshotSource");
			if (cache_inputs_ready && variant && class_getSuperclass(home) == variant && source &&
			    today_method(source, @selector(isValid), "B16@0:8")) {
				home_effect_slot = home_object_slot(variant, "_snapshotProvider", "@\"PBUICachedSnapshotEffectProvider\"");
				home_source_slot = home_object_slot(variant, "_snapshotSource", "@\"PBUIURLBackedSnapshotSource\"");
				effect_source_slot = home_object_slot(cache, "_snapshotProvider", "@\"<PBUIPosterReplicaSnapshotProviding>\"");
				if (home_effect_slot && home_source_slot && effect_source_slot)
					install(HomeCacheSetup, "PBUIPosterVariantViewController", false,
					    "_setupCachesIfNeeded", "v16@0:8", (IMP)home_cache_setup);
			}
		}
	}
	if (!profile_grids ||
	    !today_method(objc_lookUpClass("PBUISnapshotReplicaView"), @selector(effectiveStyle), "q16@0:8")) return;
	install(SnapshotRender, "PBUIBackdropCompositor", false,
	    "applyEffect:toImage:error:", "@40@0:8@16@24o^@32", (IMP)snapshot_render);
	if (!original[SnapshotRender]) return;
	install(SnapshotRequest, "PBUICachedSnapshotEffectProvider", false,
	    "snapshotSourceForObserver:", "@24@0:8@16", (IMP)snapshot_request);
}
