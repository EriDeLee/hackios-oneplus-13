static void
dodge_air_hex(char *hex, const unsigned char *digest)
{
	static const char digits[] = "0123456789abcdef";
	for (unsigned i = 0; i < CC_SHA256_DIGEST_LENGTH; i++) {
		hex[2 * i] = digits[digest[i] >> 4];
		hex[2 * i + 1] = digits[digest[i] & 15];
	}
	hex[CC_SHA256_DIGEST_LENGTH * 2] = '\0';
}

/* A prewarmed Gallium pipeline alone doesn't satisfy a synchronous
 * Metal function request. Associate successful native v2 lookups with
 * existing pipeline inputs. No function names, constants or code in logs. */
static bool
dodge_collect_variants(void)
{
	static dispatch_once_t once;
	static bool enabled;
	dispatch_once(&once, ^{
		const char *client = getprogname();
		enabled = client && !strcmp(client, "SpringBoard") && rw_env_flag_enabled("DODGE_AIR_INDEX");
	});
	return enabled;
}

static void
dodge_variant_result(uint64_t began, NSString *key, NSString *expected, id function, id base)
{
	if (!began) return;
	uint64_t elapsed = mach_absolute_time() - began;
	static unsigned requests;
	if (__atomic_fetch_add(&requests, 1u, __ATOMIC_RELAXED) >= 768) return;
	struct mach_timebase_info tb;
	if (mach_timebase_info(&tb) || !tb.denom) return;
	unsigned long long at = began * tb.numer / tb.denom / 1000;
	unsigned long long us = elapsed * tb.numer / tb.denom / 1000;
	char line[240];
	int length = 0;
	@try {
		SEL code = sel_getUid("bitcodeData");
		if (function && base && key.length == 64 && expected.length &&
		    [function respondsToSelector:code] && [[function name] isEqualToString:expected]) {
			NSUInteger stage = [function functionType];
			NSData *data = ((NSData *(*)(id, SEL))objc_msgSend)(function, code);
			if ((stage == MTLFunctionTypeVertex || stage == MTLFunctionTypeFragment ||
			    stage == MTLFunctionTypeVisible) && data.length && data.length <= (1u << 20)) {
				unsigned char digest[CC_SHA256_DIGEST_LENGTH];
				char hex[CC_SHA256_DIGEST_LENGTH * 2 + 1];
				CC_SHA256(data.bytes, (CC_LONG)data.length, digest);
				dodge_air_hex(hex, digest);
				length = snprintf(line, sizeof(line), "dodge: AIR variant v2 %llu %llu %lu %lu %s %s",
				    at, us, (unsigned long)stage, (unsigned long)data.length, key.UTF8String, hex);
			}
		}
	} @catch (id exception) {
		(void)exception;
	}
	if (!length)
		length = snprintf(line, sizeof(line), "dodge: AIR native %llu %llu result %d base %d keyed %d",
		    at, us, function != nil, base != nil, key != nil);
	if (length > 0 && (size_t)length < sizeof(line))
		sysctlbyname("kern.annibale.say", NULL, NULL, line, (size_t)length + 1);
}
