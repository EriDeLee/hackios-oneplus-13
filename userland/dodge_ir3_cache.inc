/* Export Mesa 26.2.5's completed, compressed Adreno entries. Only the
 * current AIR image's UUID and the standard two-level cache are eligible.
 * The host checks each entry again before building a read-only index. */
#include <dirent.h>
#include <stdlib.h>

enum { IR3_LIMIT = 12u << 20, IR3_ENTRIES = 4096, IR3_ITEM = 512u << 10 };
struct ir3_header {
	char magic[8], uuid[36];
	uint32_t count;
};
struct ir3_item {
	char key[64];
	uint32_t length;
};
_Static_assert(sizeof(struct ir3_header) == 48 && sizeof(struct ir3_item) == 68, "IR3 packet");

static int
ir3_hex(const char *s, size_t n)
{
	for (size_t i = 0; i < n; i++)
		if (!((s[i] >= '0' && s[i] <= '9') || (s[i] >= 'a' && s[i] <= 'f'))) return 0;
	return 1;
}

static int
ir3_folder(const char *uuid)
{
	if (strlen(uuid) != 36) return -1;
	for (int i = 0; i < 36; i++) {
		if (i == 8 || i == 13 || i == 18 || i == 23) {
			if (uuid[i] != '-') return -1;
		} else if (!ir3_hex(uuid + i, 1)) return -1;
	}
	const int flags = O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_DIRECTORY;
	int root = open("/private/var/db/annibale-ir3cache", flags);
	if (root < 0) return -1;
	int image = openat(root, uuid, flags);
	close(root);
	if (image < 0) return -1;
	int entries = openat(image, "mesa_shader_cache", flags);
	close(image);
	return entries;
}

static size_t
ir3_read(int dir, const char *leaf, unsigned char *data, size_t space)
{
	int fd = openat(dir, leaf, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
	if (fd < 0) return 0;
	struct stat st;
	size_t len = 0;
	if (!fstat(fd, &st) && S_ISREG(st.st_mode) && st.st_nlink == 1 &&
	    st.st_size > 104 && st.st_size <= IR3_ITEM && (uint64_t)st.st_size <= space &&
	    pread(fd, data, (size_t)st.st_size, 0) == st.st_size &&
	    data[0] == 1 && ir3_hex((const char *)data + 1, 64) && !data[65] &&
	    !memcmp(data + 66, "Adreno (TM) 830", sizeof("Adreno (TM) 830")) && data[82] == 8)
		len = (size_t)st.st_size;
	close(fd);
	return len;
}

static int
ir3_export(const char *uuid)
{
	int root = ir3_folder(uuid);
	if (root < 0) {
		fprintf(stderr, "dodge: IR3 cache not ready\n");
		return 0;
	}
	unsigned char *data = malloc(IR3_LIMIT);
	if (!data) { close(root); return 1; }
	struct ir3_header h = {0};
	memcpy(h.magic, "DODGIR31", sizeof(h.magic));
	memcpy(h.uuid, uuid, sizeof(h.uuid));
	size_t used = sizeof(h);
	unsigned skipped = 0;
	for (unsigned i = 0; i < 256 && h.count < IR3_ENTRIES; i++) {
		char prefix[3];
		snprintf(prefix, sizeof(prefix), "%02x", i);
		int dir = openat(root, prefix, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_DIRECTORY);
		if (dir < 0) continue;
		DIR *bucket = fdopendir(dir);
		if (!bucket) { close(dir); continue; }
		struct dirent *e;
		while (h.count < IR3_ENTRIES && (e = readdir(bucket)) != NULL) {
			struct ir3_item item;
			if (strlen(e->d_name) != 62 || !ir3_hex(e->d_name, 62)) continue;
			if (IR3_LIMIT - used <= sizeof(item)) break;
			size_t at = used + sizeof(item);
			size_t n = ir3_read(dirfd(bucket), e->d_name, data + at, IR3_LIMIT - at);
			if (!n) { skipped++; continue; }
			memcpy(item.key, prefix, 2);
			memcpy(item.key + 2, e->d_name, 62);
			item.length = (uint32_t)n;
			memcpy(data + used, &item, sizeof(item));
			used = at + n;
			h.count++;
		}
		closedir(bucket);
	}
	close(root);
	memcpy(data, &h, sizeof(h));
	uint64_t existing[2];
	size_t size = sizeof(existing);
	int result = 0;
	if (!h.count) {
		fprintf(stderr, "dodge: no complete IR3 shaders, skipped %u\n", skipped);
	} else if (sysctlbyname(outbox, existing, &size, NULL, 0) || size != sizeof(existing)) {
		result = 1;
	} else if (existing[0] != existing[1] || existing[1] < used) {
		part.total = used;
		part.offset = 0;
		while (part.offset < used) {
			size_t n = used - part.offset;
			if (n > sizeof(part.bytes)) n = sizeof(part.bytes);
			memcpy(part.bytes, data + part.offset, n);
			if (publish(n)) { result = 1; break; }
		}
		if (!result) fprintf(stderr, "dodge: staged IR3 shaders %u (%zu bytes), skipped %u\n",
		    h.count, used, skipped);
	}
	free(data);
	return result;
}
