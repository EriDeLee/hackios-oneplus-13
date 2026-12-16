/* Foundation-only replay of the compositor table. No device or compiler service. */
#import <Foundation/Foundation.h>
#include <CommonCrypto/CommonDigest.h>
#include <assert.h>
#include <dispatch/dispatch.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void
dodge_air_hex(char *out, const uint8_t *in)
{
	for (unsigned i = 0; i < 32; ++i) snprintf(out + 2 * i, 3, "%02x", in[i]);
}

#include "../userland/dodge_front.inc"

struct fixture {
	struct dodge_front_header h;
	struct dodge_front_row row[2];
};

static NSData *
index_data(struct fixture *f)
{
	CC_SHA256(f->row, sizeof(f->row), f->h.rows);
	return [NSData dataWithBytes:f length:sizeof(*f)];
}

int main(void)
{
	@autoreleasepool {
		uint8_t input[48] = {0}, other[32] = {1};
		memset(input, 7, 16);
		memset(input + 16, 9, 16);
		struct fixture f = { .h = { .length = 32, .count = 2 } };
		memcpy(f.h.magic, "DGFRONT1", sizeof(f.h.magic));
		CC_SHA256(input, 32, f.h.seed);
		for (unsigned i = 0; i < 2; ++i) {
			f.row[i].lookup[0] = 4 + i;
			f.row[i].stage = i + 1;
			f.row[i].bytes = 16;
			CC_SHA256(input + 16 * i, 16, f.row[i].digest);
		}
		NSData *valid = index_data(&f);
		assert(!dodge_front_parse(valid, input, 31));
		assert(!dodge_front_parse([valid subdataWithRange:NSMakeRange(0, valid.length - 1)], input, 32));
		input[0] = 6;
		assert(!dodge_front_parse(valid, input, 32));
		input[0] = 7;
		for (unsigned i = 0; i < 6; ++i) {
			struct fixture bad = f;
			if (i == 0) bad.row[1].lookup[0] = 4;
			if (i == 1) bad.row[1].stage = 5;
			if (i == 2) bad.row[1].bytes = DODGE_FRONT_BYTES;
			if (i == 3) bad.h.count = DODGE_FRONT_MAX + 1;
			if (i == 4) bad.h.magic[2] = 0;
			if (i == 5) bad.row[1].bytes = 0;
			assert(!dodge_front_parse(index_data(&bad), input, 32));
		}
		char hex[65];
		dodge_air_hex(hex, f.row[1].lookup);
		NSString *key = [NSString stringWithUTF8String:hex];
		struct dodge_front_build *partial = dodge_front_parse(valid, input, sizeof(input));
		assert(partial);
		dodge_front_add(partial, f.row[0].pipeline, 1, "v", input, 16);
		dodge_front_add(partial, other, 2, "f", input + 16, 16);
		dodge_front_add(partial, f.row[1].pipeline, 2, "f", input, 16);
		assert(!dodge_front_publish(partial) && !dodge_front_find(key, @"f", 2));
		struct dodge_front_build *b = dodge_front_parse(valid, input, 32);
		assert(b);
		dodge_front_add(b, f.row[1].pipeline, 2, "f", input + 16, 16);
		dodge_front_add(b, f.row[0].pipeline, 1, "v", input, 16);
		assert(!dodge_front_find(key, @"f", 2));
		assert(dodge_front_publish(b) == 2);
		NSData *expected = [NSData dataWithBytes:input + 16 length:16];
		memset(input, 0, sizeof(input));
		dispatch_apply(4096, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^(size_t i) {
			(void)i;
			assert([dodge_front_find(key, @"f", 2) isEqualToData:expected]);
			assert(!dodge_front_find(key, @"f", 1) && !dodge_front_find(key, @"other", 2));
			assert(!dodge_front_find(@"no-match", @"f", 2));
		});
		puts("Compositor AIR: checked seed, all-or-none publication, 4096 concurrent lookups passed");
	}
	return 0;
}
