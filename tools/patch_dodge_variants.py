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
    change(stitch, "\t\tfunction = descriptor != nil\n\t\t    ? rw_library_function_with_descriptor",
           """\t\tuint64_t began = dodge_collect_variants() ? mach_absolute_time() : 0;
\t\tfunction = descriptor != nil
\t\t    ? rw_library_function_with_descriptor""")
    call = "\t\t    : rw_library_function_with_constants(library, _cmd, name, values, &why);"
    change(stitch, call, call + """
\t\tif (began)
\t\t\tdodge_variant_result(began, cache_key, specialized.length ? specialized : name, function, base);""")
    # Count only file loads, not hits in the memory cache or a pipeline replay.
    change(stitch, "\t\t[rw_air_memcache setObject:data forKey:key];",
           r"""		[rw_air_memcache setObject:data forKey:key];
		static unsigned loads;
		unsigned n = __atomic_add_fetch(&loads, 1u, __ATOMIC_RELAXED);
		if (n == 1 || (n & 15u) == 0)
			rw_print("dodge: AIR function file reads %u\n", n);""")
