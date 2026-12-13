/* The loader's live ring can wrap between two USB reads. Preserve the first
 * GPU faults, memory peaks, display and camera exits independently. No
 * allocation, waiting or partial records if another CPU stops mid-copy. */
enum {
	DODGE_ERRORS = 0, DODGE_MAPPING = 6, DODGE_INFLIGHT = 18,
	DODGE_RECOVERY = 36, DODGE_TERMINAL = 44, DODGE_EXITS = 45,
	DODGE_CAMERA = 61, DODGE_RADIO = 65, DODGE_MEMORY = 73, DODGE_LINES = 89
};
static struct {
	unsigned state;
	char text[400];
} dodge_runtime_log[DODGE_LINES];

static void
dodge_save_record(unsigned start, unsigned end, const char *line)
{
	for (unsigned i = start; i < end; i++) {
		unsigned empty = 0;
		if (__atomic_load_n(&dodge_runtime_log[i].state, __ATOMIC_RELAXED) ||
		    !__atomic_compare_exchange_n(&dodge_runtime_log[i].state, &empty, 1, false,
		    __ATOMIC_RELAXED, __ATOMIC_RELAXED)) continue;
		strlcpy(dodge_runtime_log[i].text, line, sizeof(dodge_runtime_log[i].text));
		__atomic_store_n(&dodge_runtime_log[i].state, 2, __ATOMIC_RELEASE);
		break;
	}
}

static void
dodge_record_runtime_event(const char *line)
{
	if (!adreno8_init_done || adreno8_step != 23 || !platform_is_dodge()) return;
#define DODGE_MATCH(s) (strnstr(line, s, sizeof(dodge_runtime_log[0].text)) != NULL)
	if (DODGE_MATCH("dodge: GPU terminal")) {
		dodge_save_record(DODGE_TERMINAL, DODGE_EXITS, line);
	} else if (DODGE_MATCH("dodge: display exit ") || DODGE_MATCH("dodge: test exit ")) {
		dodge_save_record(DODGE_EXITS, DODGE_CAMERA, line);
	} else if (DODGE_MATCH("dodge: camera exit ")) {
		dodge_save_record(DODGE_CAMERA, DODGE_RADIO, line);
	} else if (DODGE_MATCH("dodge: radio exit ")) {
		dodge_save_record(DODGE_RADIO, DODGE_MEMORY, line);
	} else if (DODGE_MATCH("dodge: GPU peak ")) {
		dodge_save_record(DODGE_MEMORY, DODGE_LINES, line);
	} else if (DODGE_MATCH("GPU recovery ") || DODGE_MATCH("GPU allocation recovery ")) {
		dodge_save_record(DODGE_RECOVERY, DODGE_TERMINAL, line);
	} else if (DODGE_MATCH("adreno8: fault ") || DODGE_MATCH("fault context SCTLR") || DODGE_MATCH("dodge: GPU leaf ")) {
		dodge_save_record(DODGE_MAPPING, DODGE_INFLIGHT, line);
	} else if (DODGE_MATCH(" inflight: SOP ") || DODGE_MATCH("adreno8: submit ctx ")) {
		dodge_save_record(DODGE_INFLIGHT, DODGE_RECOVERY, line);
	} else if (DODGE_MATCH(" failed") || DODGE_MATCH(" fault") || DODGE_MATCH(" fatal") ||
	    DODGE_MATCH(" timed out") || DODGE_MATCH(" timeout") || DODGE_MATCH("not acknowledged") ||
	    DODGE_MATCH("last timestamp")) {
		dodge_save_record(DODGE_ERRORS, DODGE_MAPPING, line);
	}
#undef DODGE_MATCH
}

const char *dodge_runtime_log_line(unsigned i);
const char *
dodge_runtime_log_line(unsigned i)
{
	if (i >= DODGE_LINES) return NULL;
	return __atomic_load_n(&dodge_runtime_log[i].state, __ATOMIC_ACQUIRE) == 2 ?
	    dodge_runtime_log[i].text : "";
}
