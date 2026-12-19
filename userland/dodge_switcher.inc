/* 23G90 SBAppSwitcherPageView asks its Home wallpaper overlay for style
 * 14. PaperBoard owns the source, cache key, tint, blur and invalidation.
 * Ask its existing provider once at idle. Never return a substitute image,
 * install a live replica, register a wallpaper observer or retain pixels. */
@protocol DodgeHomePoster <NSObject>
- (NSInteger)variant;
- (BOOL)isSnapshotting;
- (BOOL)needsSnapshot;
- (void)snapshotIfNeeded:(BOOL)force reason:(id)reason;
@end

@protocol DodgePosterWrapper <NSObject>
- (id)rootObject;
@end

@protocol DodgePosterController <NSObject>
- (NSInteger)activeVariant;
- (id<DodgePosterWrapper>)snapshotSourceProviderForVariant:(NSInteger)variant;
@end

@protocol DodgeStyleReader <NSObject>
- (NSInteger)effectiveStyle;
@end

@protocol DodgeBakedSource <NSObject>
- (id)snapshot;
@end

@protocol DodgeSnapshotProvider <NSObject>
- (id<DodgeBakedSource>)snapshotSourceForObserver:(id)reader;
- (void)setNeedsSourceUpdate;
@end

@protocol DodgeHomeSnapshot <NSObject>
- (BOOL)isValid;
- (NSURL *)snapshotURL;
- (id)snapshot;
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
static NSHashTable *home_posters, *primed_pixels;
static bool cache_scheduled, cache_inputs_ready;
static unsigned cache_epoch, primed_epoch;
static id cache_running; /* Retained only during the synchronous main-thread call. */
static Ivar home_effect_slot, home_source_slot, effect_source_slot;
static Ivar effect_current_slot, effect_subscription_slot;
static unsigned cache_records, cache_depth;
static struct cache_call {
	uint64_t render;
	unsigned draws, depth;
} *cache_call;

/* R202 and R203 had no usable early cache observation. Remember the
 * parent, then follow PaperBoard's current Home selection at idle. */
static void
remember_poster(id controller)
{
	if (![NSThread isMainThread] || object_getClass(controller) != objc_lookUpClass("PBUIPosterViewController"))
		return;
	if (!home_posters) home_posters = [[NSHashTable weakObjectsHashTable] retain];
	[home_posters addObject:controller];
}

static void
poster_loaded(id controller, SEL cmd)
{
	((TodayAction)original[HomePosterLoaded])(controller, cmd);
	remember_poster(controller);
}

static void
poster_active(id controller, SEL cmd, NSInteger variant)
{
	((void (*)(id, SEL, NSInteger))original[HomePosterActive])(controller, cmd, variant);
	remember_poster(controller);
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
	/* Never touch a weak table from an invalidating worker. Reject
	 * identity across any invalidation, including an unrelated one. */
	__atomic_fetch_add(&cache_epoch, 1u, __ATOMIC_ACQ_REL);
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
	bool priming = cache_running == provider && object_getClass(reader) == [DodgeSwitcherRequest class];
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
	bool attached = primed_epoch == __atomic_load_n(&cache_epoch, __ATOMIC_ACQUIRE);
	bool same = attached && valid && !priming && style == 14 &&
	    [primed_pixels containsObject:provider] && [primed_pixels containsObject:pixels];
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
prime_switcher_cache(unsigned generation, unsigned visibility, bool *retry)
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
	unsigned epoch = __atomic_load_n(&cache_epoch, __ATOMIC_ACQUIRE);
	if (!home_posters.count) return "Switcher Home cache skipped: no poster controller";
	if (home_posters.count != 1) return "Switcher Home cache skipped: multiple posters";
	id<DodgePosterController> poster = [home_posters anyObject];
	if (!poster || [poster activeVariant] != 1) return "Switcher Home cache skipped: inactive Home";
	/* 23G90 returns the existing Home wrapper. Do not ask the child for
	 * snapshotSourceProvider: that getter may start a new snapshot. */
	id<DodgePosterWrapper> wrapper = [poster snapshotSourceProviderForVariant:1];
	if (!wrapper || object_getClass(wrapper) != objc_lookUpClass("PBUIDynamicProviderWrapper"))
		return "Switcher Home cache skipped: Home wrapper";
	id<DodgeHomePoster> owner = [wrapper rootObject];
	if (!owner) {
		if (retry) *retry = true;
		return "Switcher Home cache skipped: no Home root";
	}
	if (object_getClass(owner) != objc_lookUpClass("PBUIPosterHomeViewController") || [owner variant] != 1)
		return "Switcher Home cache skipped: other root";
	id<DodgeSnapshotProvider> provider = object_getIvar(owner, home_effect_slot);
	if (!provider || object_getClass(provider) != objc_lookUpClass("PBUICachedSnapshotEffectProvider"))
		return "Switcher Home cache skipped: provider";
	id<DodgeHomeSnapshot> image = object_getIvar(owner, home_source_slot);
	if (!image || object_getClass(image) != objc_lookUpClass("PBUIURLBackedSnapshotSource"))
		return "Switcher Home cache skipped: no file source";
	if (object_getIvar(provider, effect_source_slot) != image)
		return "Switcher Home cache skipped: source changed";
	uint32_t free_pages = 0;
	size_t n = sizeof(free_pages);
	if (sysctlbyname("kern.memorystatus_available_pages", &free_pages, &n, NULL, 0) ||
	    n != sizeof(free_pages) || free_pages == UINT32_MAX || free_pages < 65536)
		return "Switcher Home cache skipped: memory";
	if ([NSProcessInfo processInfo].thermalState >= NSProcessInfoThermalStateSerious)
		return "Switcher Home cache skipped: thermal";
	/* isValid checks the decoded image. R211/R213: even the file was
	 * absent. Let PaperBoard handle a pending Home snapshot with force
	 * off. It checks the scene, snapshot eligibility and pending work.
	 * Re-read the whole graph once at idle, without retaining any views. */
	if (![image isValid]) {
		NSURL *url = [image snapshotURL];
		if (url && !url.isFileURL) return "Switcher Home cache skipped: non-file source";
		if (!url || ![url checkResourceIsReachableAndReturnError:NULL]) {
			if (retry) {
				*retry = true;
				if (url && ![owner isSnapshotting] && [owner needsSnapshot] &&
				    epoch == __atomic_load_n(&cache_epoch, __ATOMIC_ACQUIRE) &&
				    generation == home_generation && visibility == visibility_generation)
					[owner snapshotIfNeeded:NO reason:@"Home wallpaper effect"];
			}
			return "Switcher Home cache skipped: no local snapshot";
		}
		if (![image snapshot] || ![image isValid]) return "Switcher Home cache skipped: snapshot not ready";
	}
	if (epoch != __atomic_load_n(&cache_epoch, __ATOMIC_ACQUIRE) || [wrapper rootObject] != owner ||
	    [poster activeVariant] != 1 || object_getIvar(owner, home_effect_slot) != provider ||
	    object_getIvar(owner, home_source_slot) != image || object_getIvar(provider, effect_source_slot) != image ||
	    generation != home_generation || visibility != visibility_generation)
		return "Switcher Home cache skipped: changed during decode";
	/* Before its first subscriber the effect provider may still lack a
	 * baked source. Refresh it once through the native path. Do not touch
	 * an active subscription, replace the source or attach a replica. */
	if (!object_getIvar(provider, effect_current_slot) && !object_getIvar(provider, effect_subscription_slot))
		[provider setNeedsSourceUpdate];
	id<DodgeBakedSource> current = object_getIvar(provider, effect_current_slot);
	if (!current || object_getClass(current) != objc_lookUpClass("PBUIBakedEffectSnapshotSource") ||
	    ![image isValid] || ![current snapshot] || [current snapshot] != [image snapshot])
		return "Switcher Home cache skipped: source not current";
	if (epoch != __atomic_load_n(&cache_epoch, __ATOMIC_ACQUIRE) || [wrapper rootObject] != owner ||
	    [poster activeVariant] != 1 || object_getIvar(owner, home_effect_slot) != provider ||
	    generation != home_generation || visibility != visibility_generation)
		return "Switcher Home cache skipped: invalidated";
	DodgeSwitcherRequest *request = [[DodgeSwitcherRequest alloc] initWithTraits:traits];
	if (!request) return "Switcher Home cache skipped: request";
	cache_running = [provider retain];
	bool ok = false;
	@try {
		id<DodgeBakedSource> source = [provider snapshotSourceForObserver:request];
		id pixels = object_getClass(source) == objc_lookUpClass("PBUIBakedEffectSnapshotSource") ? [source snapshot] : nil;
		ok = pixels && generation == home_generation && visibility == visibility_generation &&
		    [wrapper rootObject] == owner && [poster activeVariant] == 1 &&
		    object_getIvar(owner, home_effect_slot) == provider && object_getIvar(owner, home_source_slot) == image &&
		    object_getIvar(provider, effect_source_slot) == image && [image isValid] &&
		    epoch == __atomic_load_n(&cache_epoch, __ATOMIC_ACQUIRE);
		if (ok && profile_grids) {
			primed_epoch = epoch;
			primed_pixels = [[NSHashTable hashTableWithOptions:NSPointerFunctionsWeakMemory |
			    NSPointerFunctionsObjectPointerPersonality] retain];
			[primed_pixels addObject:provider];
			[primed_pixels addObject:pixels];
		}
	} @finally {
		cache_running = nil;
		[provider release];
		[request release];
	}
	return ok ? NULL : "Switcher Home cache skipped: no valid image";
}

static void
try_switcher_cache(unsigned generation, unsigned visibility, bool first)
{
	dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (first ? 6 : 5) * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
		[[NSRunLoop mainRunLoop] performInModes:@[NSDefaultRunLoopMode] block:^{
			@autoreleasepool {
				bool retry = false;
				const char *reason = prime_switcher_cache(generation, visibility, first ? &retry : NULL);
				if (retry) {
					note_once(SnapshotLater, "Switcher Home cache waiting for native source");
					try_switcher_cache(generation, visibility, false);
				} else if (reason) note_once(SnapshotSkipped, reason);
				else note_once(SnapshotPrimed, "Switcher Home cache requested");
			}
		}];
	});
}

static void
schedule_switcher_cache(void)
{
	if (cache_scheduled) return;
	cache_scheduled = true;
	try_switcher_cache(home_generation, visibility_generation, true);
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
		Class variant = objc_lookUpClass("PBUIPosterVariantViewController");
		Class parent = objc_lookUpClass("PBUIPosterViewController");
		Class wrapper = objc_lookUpClass("PBUIDynamicProviderWrapper");
		Class source = objc_lookUpClass("PBUIURLBackedSnapshotSource");
		if (home && variant && class_getSuperclass(home) == variant && parent && wrapper && source &&
		    today_method(home, @selector(variant), "q16@0:8") &&
		    today_method(home, @selector(isSnapshotting), "B16@0:8") &&
		    today_method(home, @selector(needsSnapshot), "B16@0:8") &&
		    today_method(home, @selector(snapshotIfNeeded:reason:), "v28@0:8B16@20") &&
		    today_method(parent, @selector(activeVariant), "q16@0:8") &&
		    today_method(parent, @selector(snapshotSourceProviderForVariant:), "@24@0:8q16") &&
		    today_method(wrapper, @selector(rootObject), "@16@0:8") &&
		    today_method(cache, @selector(setNeedsSourceUpdate), "v16@0:8") &&
		    today_method(source, @selector(snapshotURL), "@16@0:8") &&
		    today_method(source, @selector(snapshot), "@16@0:8") &&
		    today_method(source, @selector(isValid), "B16@0:8")) {
			home_effect_slot = home_object_slot(variant, "_snapshotProvider", "@\"PBUICachedSnapshotEffectProvider\"");
			home_source_slot = home_object_slot(variant, "_snapshotSource", "@\"PBUIURLBackedSnapshotSource\"");
			effect_source_slot = home_object_slot(cache, "_snapshotProvider", "@\"<PBUIPosterReplicaSnapshotProviding>\"");
			effect_current_slot = home_object_slot(cache, "_currentSource", "@\"PBUIBakedEffectSnapshotSource\"");
			effect_subscription_slot = home_object_slot(cache, "_snapshotSubscription", "@\"<BSInvalidatable>\"");
			if (home_effect_slot && home_source_slot && effect_source_slot && effect_current_slot && effect_subscription_slot) {
				install(SnapshotInvalidate, "PBUICachedSnapshotEffectProvider", false,
				    "invalidate", "v16@0:8", (IMP)snapshot_invalidated);
				install(HomePosterLoaded, "PBUIPosterViewController", false,
				    "viewDidLoad", "v16@0:8", (IMP)poster_loaded);
				install(HomePosterActive, "PBUIPosterViewController", false,
				    "setActiveVariant:", "v24@0:8q16", (IMP)poster_active);
				cache_inputs_ready = original[SnapshotInvalidate] && original[HomePosterLoaded] && original[HomePosterActive];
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
