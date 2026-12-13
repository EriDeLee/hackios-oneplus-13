"""Instrument native shader specialization without changing its keys or fallback."""
from pathlib import Path


def patch(driver: Path, change):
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
