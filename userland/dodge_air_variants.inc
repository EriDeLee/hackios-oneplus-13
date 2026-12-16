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

static uint64_t dodge_front_charge(uint64_t, bool, bool);
static _Thread_local bool dodge_front_inside;

/* The 23G90 compositor sets both a specialized name and constants before
 * calling newFunctionWithDescriptor:. Require a genuine native result and
 * a complete v2 key; omit names and all constant bytes from the trace. */
static void
dodge_front_observe(uint64_t began, NSString *key, NSString *specialized, id values, id function, id base)
{
	uint64_t end = mach_absolute_time();
	if (!began || end <= began) return;
	@try {
		bool keyed = key.length == 64 && specialized.length && values && base && function;
		uint64_t serial = dodge_front_charge(end - began, keyed, false);
		if (!serial || !keyed || end - began < 24000) return;
		static unsigned samples;
		if (__atomic_fetch_add(&samples, 1u, __ATOMIC_RELAXED) >= 512) return;
		SEL code = sel_getUid("bitcodeData");
		if (![function respondsToSelector:code] || ![[function name] isEqualToString:specialized]) return;
		NSUInteger stage = [function functionType];
		if ((stage != MTLFunctionTypeVertex && stage != MTLFunctionTypeFragment) ||
		    stage != [base functionType]) return;
		NSData *body = ((NSData *(*)(id, SEL))objc_msgSend)(function, code);
		if (!body.length || body.length > (1u << 20)) return;
		uint8_t digest[32];
		char hex[65], line[240];
		CC_SHA256(body.bytes, (CC_LONG)body.length, digest);
		dodge_air_hex(hex, digest);
		int n = snprintf(line, sizeof(line), "dodge: front key v1 %llu %llu %llu %llu %lu %lu %s %s",
		    (unsigned long long)dodge_front_epoch, (unsigned long long)serial,
		    (unsigned long long)began, (unsigned long long)end,
		    (unsigned long)stage, (unsigned long)body.length, key.UTF8String, hex);
		if (n > 0 && (size_t)n < sizeof(line))
			sysctlbyname("kern.annibale.say", NULL, NULL, line, (size_t)n + 1);
	} @catch (id exception) {
		(void)exception;
	}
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
