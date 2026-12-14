/* RAM boots: export completed pipeline records using the existing loader
 * recording handoff. Run infrequently, outside Metal. The opt-in UI packet
 * has four fixed slots, not filenames supplied by the host or the apps. */
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <unistd.h>

#define CACHE_DIR "/private/var/db/annibale-pipeharvest/"
#define CACHE_MAX (16u << 20)
static const char *const paths[] = {
	CACHE_DIR "backboardd.harvest", CACHE_DIR "SpringBoard.harvest",
	CACHE_DIR "WidgetRenderer_Default.harvest", CACHE_DIR "MercuryPosterExtension.harvest",
};
struct ui_header {
	char magic[8];
	uint32_t length[4];
};
_Static_assert(sizeof(struct ui_header) == 24 && sizeof(paths) / sizeof(paths[0]) == 4, "UI cache layout");
static const char outbox[] = "kern.annibale.outbox";
static struct {
	uint64_t total, offset;
	unsigned char bytes[32768];
} part;

static uint32_t
completed(int fd, unsigned *records)
{
	struct stat st;
	if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_nlink != 1 ||
	    st.st_size < 80 || st.st_size > CACHE_MAX) return 0;
	/* Capture only through a complete record. Metal appends under its own
	 * lock and can be halfway through the tail at the time of fstat. */
	uint32_t head[4];
	if (pread(fd, head, sizeof(head), 0) != (ssize_t)sizeof(head) || memcmp(head, "ANNHARV1", 8) ||
	    !head[2] || head[2] > 65536 || head[3]) return 0;
	off_t end = 16;
	unsigned count = 0;
	while (end + 64 <= st.st_size && count < 512) {
		uint32_t prefix[2];
		if (pread(fd, prefix, 8, end) != 8 || prefix[0] != 0x48455243u ||
		    prefix[1] < head[2] + 64 || prefix[1] > st.st_size - end) break;
		end += prefix[1];
		count++;
	}
	*records = count;
	return count ? (uint32_t)end : 0;
}

static int
publish(size_t n)
{
	if (sysctlbyname(outbox, NULL, NULL, &part, n + 16)) return -1;
	part.offset += n;
	return 0;
}

#include "dodge_ir3_cache.inc"

int main(int argc, char **argv)
{
	char args[1024] = {0};
	size_t size = sizeof(args);
	int ui = argc == 2 && !strcmp(argv[1], "--ui");
	int ir3 = argc == 3 && !strcmp(argv[1], "--ir3");
	if ((argc != 1 && !ui && !ir3) || sysctlbyname("kern.bootargs", args, &size, NULL, 0) ||
	    size >= sizeof(args) || !strstr(args, "outbox_mb=16") || strstr(args, "rec_") ||
	    ((ui || ir3) && !strstr(args, "dodge_gestures=1"))) return 0;
	if (ir3) {
		if (!strstr(args, "rootdev=md0") || strstr(args, "root_apfs=") || strstr(args, "ufs=")) return 0;
		return ir3_export(argv[2]);
	}
	struct ui_header header = {0};
	memcpy(header.magic, "DODGEUI1", sizeof(header.magic));
	int files[4] = {-1, -1, -1, -1};
	unsigned counts[4] = {0};
	const unsigned slots = ui ? 4 : 1;
	int result = 0;
	part.offset = 0;
	part.total = ui ? sizeof(header) : 0;
	/* Keep each descriptor open through export. If a renderer hasn't
	 * started yet, leave the last completed publication intact. */
	for (unsigned i = 0; i < slots; i++) {
		files[i] = open(paths[i], O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
		if (files[i] < 0) goto out;
		header.length[i] = completed(files[i], &counts[i]);
		if (!header.length[i] || header.length[i] > CACHE_MAX - part.total) goto out;
		part.total += header.length[i];
	}
	uint64_t existing[2];
	size = sizeof(existing);
	result = 1;
	if (sysctlbyname(outbox, existing, &size, NULL, 0) || size != sizeof(existing)) goto out;
	if (existing[0] == existing[1] && existing[1] >= part.total) {
		result = 0;
		goto out;
	}
	if (ui) {
		memcpy(part.bytes, &header, sizeof(header));
		if (publish(sizeof(header))) goto out;
	}
	for (unsigned i = 0; i < slots; i++) {
		for (uint32_t off = 0; off < header.length[i]; ) {
			size_t n = header.length[i] - off;
			if (n > sizeof(part.bytes)) n = sizeof(part.bytes);
			if (pread(files[i], part.bytes, n, off) != (ssize_t)n || publish(n)) goto out;
			off += (uint32_t)n;
		}
	}
	if (part.offset != part.total) goto out;
	if (ui) fprintf(stderr, "dodge: staged UI pipelines %u/%u/%u/%u (%llu bytes)\n",
	    counts[0], counts[1], counts[2], counts[3], (unsigned long long)part.total);
	else fprintf(stderr, "dodge: staged %u Metal pipelines (%llu bytes)\n",
	    counts[0], (unsigned long long)part.total);
	result = 0;
out:
	for (unsigned i = 0; i < slots; i++) if (files[i] >= 0) close(files[i]);
	return result;
}
