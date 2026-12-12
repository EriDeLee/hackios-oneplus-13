/* RAM boots: export just the compositor's completed pipeline records using
 * the existing loader recording handoff. Run infrequently, outside Metal. */
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <unistd.h>

static const char path[] = "/private/var/db/annibale-pipeharvest/backboardd.harvest";
static const char outbox[] = "kern.annibale.outbox";
static struct {
	uint64_t total, offset;
	unsigned char bytes[32768];
} part;

int main(void)
{
	char args[1024] = {0};
	size_t size = sizeof(args);
	if (sysctlbyname("kern.bootargs", args, &size, NULL, 0) || size >= sizeof(args) ||
	    !strstr(args, "outbox_mb=16") || strstr(args, "rec_")) return 0;
	int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
	if (fd < 0) return 0;
	struct stat st;
	if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_nlink != 1 ||
	    st.st_size < 80 || st.st_size > (16 << 20)) return 0;
	uint64_t existing[2];
	size = sizeof(existing);
	if (sysctlbyname(outbox, existing, &size, NULL, 0) || size != sizeof(existing)) return 1;
	/* Capture only through a complete record. Metal appends under its own
	 * lock and can be halfway through the tail at the time of fstat. */
	uint32_t head[4];
	if (pread(fd, head, sizeof(head), 0) != (ssize_t)sizeof(head) || memcmp(head, "ANNHARV1", 8) ||
	    !head[2] || head[2] > 65536 || head[3]) return 1;
	off_t end = 16;
	unsigned count = 0;
	while (end + 64 <= st.st_size && count < 512) {
		uint32_t prefix[2];
		if (pread(fd, prefix, 8, end) != 8 || prefix[0] != 0x48455243u ||
		    prefix[1] < head[2] + 64 || prefix[1] > st.st_size - end) break;
		end += prefix[1];
		count++;
	}
	if (!count || (existing[0] == existing[1] && existing[1] >= (uint64_t)end)) return 0;
	part.total = (uint64_t)end;
	while (part.offset < part.total) {
		size_t n = part.total - part.offset;
		if (n > sizeof(part.bytes)) n = sizeof(part.bytes);
		if (pread(fd, part.bytes, n, (off_t)part.offset) != (ssize_t)n ||
		    sysctlbyname(outbox, NULL, NULL, &part, n + 16)) return 1;
		part.offset += n;
	}
	close(fd);
	fprintf(stderr, "dodge: staged %u Metal pipelines (%lld bytes)\n", count, (long long)end);
	return 0;
}
