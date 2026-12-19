"""Instrument native shader specialization without changing its keys or fallback."""
from pathlib import Path


def patch(driver: Path, change):
    # ExtensionKit starts these producers outside the launchd jobs that
    # receive the FOZ settings. Only opt in on a helper with both files.
    diag = driver / "annibalemetal_diag.inc"
    anchor = "\tsize_t self_length = strlen(self);"
    change(diag, anchor, anchor + r'''
	if ((!strcmp(self, "WidgetRenderer_Default") || !strcmp(self, "MercuryPosterExtension")) &&
	    !getenv("MESA_DISK_CACHE_SINGLE_FILE") &&
	    !getenv("MESA_DISK_CACHE_COMBINE_RW_WITH_RO_FOZ") &&
	    !getenv("MESA_DISK_CACHE_READ_ONLY_FOZ_DBS") &&
	    !access("/annibale/share/dodge_idx.foz", F_OK) && !access("/annibale/share/dodge.foz", F_OK)) {
		if (!setenv("MESA_DISK_CACHE_READ_ONLY_FOZ_DBS", "dodge", 0)) {
			if (!setenv("MESA_DISK_CACHE_COMBINE_RW_WITH_RO_FOZ", "true", 0))
				rw_print("dodge: extension IR3 replay enabled\n");
			else
				unsetenv("MESA_DISK_CACHE_READ_ONLY_FOZ_DBS");
		}
	}''')
    stitch = driver / "annibalemetal_stitch.inc"
    front = Path(__file__).resolve().parents[1] / "userland/dodge_front.inc"
    anchor = "static NSCache *rw_air_memcache;"
    change(stitch, anchor, front.read_text("utf8") + "\n" + anchor)
    change(stitch, "\t\t\tif (cached != nil) {\n\t\t\t\tfunction = rw_specialize_by_proxy",
           """\t\t\tbool from_seed = false;
\t\t\tif (!cached && cache_key && descriptor && values && specialized.length && base &&
\t\t\t    __atomic_load_n(&dodge_front_table, __ATOMIC_ACQUIRE)) {
\t\t\t\tcached = dodge_front_find(cache_key, specialized, [base functionType]);
\t\t\t\tfrom_seed = cached != nil;
\t\t\t}
\t\t\tif (cached != nil) {
\t\t\t\tfunction = rw_specialize_by_proxy""")
    change(stitch, "\t\t\t\tif (function != nil)\n\t\t\t\t\treturn function;",
           r"""				if (function != nil) {
					if (from_seed) {
						static unsigned hits;
						unsigned n = __atomic_add_fetch(&hits, 1u, __ATOMIC_RELAXED);
						if (dodge_commit_clock && !dodge_front_inside) dodge_front_charge(0, false, true);
						if (!(n & (n - 1))) rw_print("dodge: compositor AIR hits %u\n", n);
					}
					return function;
				}""")
    call = """function = descriptor != nil
\t\t    ? rw_library_function_with_descriptor(library, _cmd, descriptor, &why)
\t\t    : rw_library_function_with_constants(library, _cmd, name, values, &why);"""
    change(stitch, "\t\t" + call, """\t\tbool observe = dodge_commit_clock && !dodge_front_inside;
\t\tuint64_t began = (observe || dodge_collect_variants()) ? mach_absolute_time() : 0;
\t\tif (observe) dodge_front_inside = true;
\t\t@try {
\t\t\t""" + call.replace("\n", "\n\t") + """
\t\t\tif (observe)
\t\t\t\tdodge_front_observe(began, cache_key, specialized, descriptor ? values : nil, function, base);
\t\t\telse if (began)
\t\t\t\tdodge_variant_result(began, cache_key, specialized.length ? specialized : name, function, base);
\t\t} @finally {
\t\t\tif (observe) dodge_front_inside = false;
\t\t}""")
    patch_replay(driver / "annibalemetal_prewarm.inc", change)
    # Count only file loads, not hits in the memory cache or a pipeline replay.
    change(stitch, "\t\t[rw_air_memcache setObject:data forKey:key];",
           r"""		[rw_air_memcache setObject:data forKey:key];
		static unsigned loads;
		unsigned n = __atomic_add_fetch(&loads, 1u, __ATOMIC_RELAXED);
		if (n == 1 || (n & 15u) == 0)
			rw_print("dodge: AIR function file reads %u\n", n);""")


def patch_replay(replay: Path, change):
    anchor = "static void *\nrw_prewarm_thread(void *arg)"
    change(replay, anchor, r"""static struct dodge_front_build *
dodge_front_open(const uint8_t *bytes, size_t size)
{
	if (!getprogname() || strcmp(getprogname(), "backboardd")) return NULL;
	char args[1024] = {0};
	size_t n = sizeof(args);
	if (sysctlbyname("kern.bootargs", args, &n, NULL, 0) || !n || n > sizeof(args) || args[n - 1] ||
	    !dodge_has_flag(args, "dodge_direct=1") || dodge_has_flag(args, "dodge_air=0") ||
	    !dodge_has_flag(args, "dodge_gestures=1") || !dodge_has_flag(args, "dodge_timing=1") ||
	    !dodge_has_flag(args, "dodge_ui_scale=4") || !dodge_has_flag(args, "batt_dsp=4")) return NULL;
	/* Only a helper packaged with both new Metal entry points and a
	 * validated index opts in. Older helpers still require trial 20. */
	if (!dodge_has_flag(args, "dodge_perf=20") &&
	    access("/annibale/share/dodge-front-auto-v1", F_OK) != 0) return NULL;
	@autoreleasepool {
		NSData *index = [NSData dataWithContentsOfFile:@DODGE_FRONT_PATH options:0 error:NULL];
		struct dodge_front_build *b = dodge_front_parse(index, bytes, size);
		if (!b) rw_print("dodge: compositor AIR index unavailable\n");
		return b;
	}
}

""" + anchor)
    anchor = "\t\tunsigned records = 0, replayed = 0, cached = 0, theirs = 0, failed = 0, bad = 0;"
    change(replay, anchor, anchor + "\n\t\tstruct dodge_front_build *front = dodge_front_open(bytes, (size_t)size);")
    anchor = "\t\t\tif (rw_pipe_present(job->device, key)) {"
    change(replay, anchor, """\t\t\tif (front && !rec.num_linked) {
\t\t\t\tdodge_front_add(front, key, 1, rec.vname, rec.vair, rec.vair_len);
\t\t\t\tdodge_front_add(front, key, 2, rec.fname, rec.fair, rec.fair_len);
\t\t\t}
""" + anchor)
    anchor = "\t\tfree(bytes);\n\t\tif (records != 0) {"
    change(replay, anchor, r"""		if (front) {
			unsigned total = front->count;
			unsigned ready = dodge_front_publish(front);
			rw_print("dodge: compositor AIR ready %u of %u\n", ready, total);
		}
""" + anchor)
