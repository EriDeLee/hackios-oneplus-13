/* Compile against the patched station header. No radio, user data or network. */
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include "annibale_sta.h"
#if __STDC_HOSTED__
#include <string.h>
#else
void *memcpy(void *, const void *, size_t);
int memcmp(const void *, const void *, size_t);
void *memset(void *, int, size_t);
#endif
#include "../kernel/files/bsd/dev/dodge/dodge_wifi.h"
#include "../kernel/files/bsd/dev/dodge/dodge_scan.h"

#define CHECK(expr) do { if (!(expr)) return __LINE__; } while (0)

static int
networks(void)
{
	static const uint8_t open[] = { 0, 1, 'a', 1, 1, 0x82 };
	static const uint8_t old[] = { 221, 4, 0, 0x50, 0xf2, 1 };
	uint8_t eap[] = { 48, 20, 1, 0, 0, 15, 172, 4, 1, 0, 0, 15, 172, 4, 1, 0, 0, 15, 172, 1, 0x80, 0 };
	uint8_t both[] = { 48, 24, 1, 0, 0, 15, 172, 4, 1, 0, 0, 15, 172, 4, 2, 0,
	                   0, 15, 172, 2, 0, 15, 172, 1, 0, 0 };
	uint8_t out[24] = { 0 };
	CHECK(dodge_wifi_mode(1, 0, 0, 0) == ANNIBALE_STA_OPEN);
	CHECK(dodge_wifi_mode(1, 4, 0, 0) == ANNIBALE_STA_WPA2_EAP);
	CHECK(dodge_wifi_mode(1, 8, 10, 8) == ANNIBALE_STA_WPA2_PSK);
	CHECK(dodge_wifi_mode(1, 8, 6, 32) == ANNIBALE_STA_WPA2_PSK);
	CHECK(dodge_wifi_mode(1, 8, 0, 0) < 0 && dodge_wifi_mode(1, 4, 10, 12) < 0);
	CHECK(dodge_wifi_mode(1, 12, 0, 0) < 0 && dodge_wifi_mode(2, 0, 0, 0) < 0);
	CHECK(dodge_auth_upper(ANNIBALE_STA_WPA2_EAP) == 4 && dodge_auth_upper(ANNIBALE_STA_OPEN) == 0);
	CHECK(dodge_wifi_compatible(ANNIBALE_STA_OPEN, 1, open, sizeof(open)));
	CHECK(!dodge_wifi_compatible(ANNIBALE_STA_OPEN, 17, open, sizeof(open)));
	CHECK(!dodge_wifi_compatible(ANNIBALE_STA_OPEN, 1, old, sizeof(old)));
	CHECK(!dodge_wifi_compatible(ANNIBALE_STA_OPEN, 1, eap, sizeof(eap)));
	CHECK(!dodge_wifi_compatible(ANNIBALE_STA_OPEN, 1, open, sizeof(open) - 1));
	CHECK(dodge_wifi_rsn(ANNIBALE_STA_OPEN, out) == 0);
	CHECK(dodge_wifi_compatible(ANNIBALE_STA_WPA2_EAP, 17, eap, sizeof(eap)));
	CHECK(!dodge_wifi_compatible(ANNIBALE_STA_WPA2_PSK, 17, eap, sizeof(eap)));
	CHECK(dodge_wifi_compatible(ANNIBALE_STA_WPA2_PSK, 17, both, sizeof(both)));
	CHECK(dodge_wifi_compatible(ANNIBALE_STA_WPA2_EAP, 17, both, sizeof(both)));
	CHECK(dodge_wifi_rsn(ANNIBALE_STA_WPA2_EAP, out) == 22 && !memcmp(out, eap, 20));
	CHECK(dodge_wifi_rsn(ANNIBALE_STA_WPA2_PSK, out) == 22 && out[19] == 2);
	for (unsigned i = 0; i < sizeof(eap); i++)
		CHECK(!dodge_wifi_compatible(ANNIBALE_STA_WPA2_EAP, 17, eap, i));
	eap[20] |= 0x40;
	CHECK(!dodge_wifi_compatible(ANNIBALE_STA_WPA2_EAP, 17, eap, sizeof(eap)));
	eap[20] = 0;
	eap[14] = 2;
	CHECK(!dodge_wifi_compatible(ANNIBALE_STA_WPA2_EAP, 17, eap, sizeof(eap)));
	eap[14] = 1;
	eap[7] = 2;
	CHECK(!dodge_wifi_compatible(ANNIBALE_STA_WPA2_EAP, 17, eap, sizeof(eap)));
	return 0;
}

static int
scan_schedule(void)
{
	const uint64_t second = 1000000000ull;
	struct dodge_scan_history history = { 0 };
	CHECK(dodge_scan_channel(2412) == 1 && dodge_scan_channel(2484) == 14);
	CHECK(dodge_scan_channel(5745) == 149 && dodge_scan_channel(5785) == 157);
	CHECK(!dodge_scan_channel(5935) && !dodge_scan_channel(5975));
	CHECK(dodge_scan_action(&history, 5785, false, true, true, false, 0, false, second) == DODGE_VISIT);
	CHECK(dodge_scan_action(&history, 5260, true, true, true, false, 0, false, second) == DODGE_SKIP);
	history.last_list = history.seen[157] = second;
	CHECK(dodge_scan_action(&history, 5785, false, true, true, false, 0, true, 2 * second) == DODGE_REUSE);
	CHECK(dodge_scan_action(&history, 5745, false, true, true, false, 0, true, 2 * second) == DODGE_VISIT);
	CHECK(dodge_scan_action(&history, 5785, false, false, false, false, 0, true, 2 * second) == DODGE_VISIT);
	CHECK(dodge_scan_action(&history, 5260, true, true, true, false, 0, false, 2 * second) == DODGE_VISIT);
	CHECK(dodge_scan_action(&history, 5260, true, true, true, false, 0, true, 4 * second) == DODGE_VISIT);
	CHECK(dodge_scan_action(&history, 5745, false, true, true, true, second, true, 6 * second) == DODGE_REUSE);
	CHECK(dodge_scan_action(&history, 5745, false, false, false, true, second, true, 6 * second) == DODGE_VISIT);
	CHECK(dodge_scan_action(&history, 5745, false, true, true, true, second, true, 7 * second) == DODGE_VISIT);
	/* The split 23G90 list has every enabled 5 GHz channel, even
	 * though it does not ask for a single 2.4 GHz channel. */
	struct dodge_scan_band five = { 0 };
	for (unsigned ch = 1; ch <= 11; ch++) dodge_scan_note(&five, 2407 + ch * 5, false, false);
	dodge_scan_note(&five, 5975, false, false);
	CHECK(dodge_scan_cold_24(&five, 11, true, false, 0));
	CHECK(!dodge_scan_cold_24(&five, 10, true, false, 0));
	CHECK(!dodge_scan_cold_24(&five, 11, false, false, 0));
	CHECK(!dodge_scan_cold_24(&five, 11, true, true, 0));
	CHECK(!dodge_scan_cold_24(&five, 11, true, false, second));
	for (unsigned i = 0; i < 24; i++) dodge_scan_note(&five, 5180 + i * 20, true, i >= 9);
	CHECK(five.enabled == 24 && five.fast == 9 && dodge_scan_whole_band(&five));
	CHECK(!dodge_scan_cold_24(&five, 11, true, false, 0));
	dodge_scan_note(&five, 5785, false, false);
	CHECK(!dodge_scan_whole_band(&five));
	five = (struct dodge_scan_band){ 0 };
	dodge_scan_note(&five, 5300, true, true);
	CHECK(!dodge_scan_whole_band(&five));
	history.seen[52] = second;
	CHECK(dodge_scan_action(&history, 5260, true, true, true, false, 0, true, 20 * second) == DODGE_REUSE);
	CHECK(dodge_scan_action(&history, 5260, true, true, true, false, 0, true, 21 * second) == DODGE_SKIP);
	CHECK(dodge_scan_action(&history, 5260, true, true, true, false, 0, true, 41 * second) == DODGE_VISIT);
	CHECK(dodge_scan_action(&history, 5260, true, true, true, true, second, true, 21 * second) == DODGE_VISIT);
	CHECK(dodge_scan_action(&history, 5260, true, true, true, false, 0, false, 21 * second) == DODGE_VISIT);
	CHECK(dodge_scan_action(&history, 5260, true, true, false, false, 0, true, 4 * second) == DODGE_VISIT);
	CHECK(dodge_scan_action(&history, 5260, true, false, true, false, 0, true, 2 * second) == DODGE_VISIT);
	CHECK(!dodge_scan_fresh(second, 0, 60) && !dodge_scan_fresh(second, second + 1, 60));
	CHECK(!dodge_scan_fresh(61 * second, second, 60));
	return 0;
}

static int
lease(void)
{
	uint8_t frame[298] = { 0 };
	uint8_t *ip = frame + 14, *udp = ip + 20;
	frame[12] = 8;
	ip[0] = 0x45;
	ip[2] = 1; ip[3] = 28; ip[9] = 17;
	udp[1] = 68; udp[3] = 67; udp[4] = 1; udp[5] = 8; udp[8] = 1;
	memcpy(udp + 244, "\x63\x82\x53\x63\x00\x35\x01\x01\xff", 9);
	CHECK(dodge_wifi_length(26, 298) == 318 && dodge_wifi_length(24, 18) == 36);
	CHECK(dodge_dhcp_stage(frame, sizeof(frame), true) == 1);
	CHECK(!dodge_dhcp_stage(frame, sizeof(frame), false));
	udp[251] = 3;
	CHECK(dodge_dhcp_stage(frame, sizeof(frame), true) == 3);
	udp[1] = 67; udp[3] = 68; udp[8] = 2; udp[251] = 2;
	CHECK(dodge_dhcp_stage(frame, sizeof(frame), false) == 2);
	udp[251] = 5;
	CHECK(dodge_dhcp_stage(frame, sizeof(frame), false) == 5);
	for (unsigned n = 0; n < sizeof(frame); n++) CHECK(!dodge_dhcp_stage(frame, n, false));
	udp[250] = 40;
	CHECK(!dodge_dhcp_stage(frame, sizeof(frame), false));
	udp[250] = 1; ip[6] = 0x20;
	CHECK(!dodge_dhcp_stage(frame, sizeof(frame), false));
	ip[6] = 0; udp[5] = 9;
	CHECK(!dodge_dhcp_stage(frame, sizeof(frame), false));
	return 0;
}

static int
frames(void)
{
	const int mode = ANNIBALE_STA_WPA2_EAP;
	uint8_t ap[6] = { 2, 0, 0, 0, 0, 1 }, own[6] = { 2, 0, 0, 0, 0, 2 };
	uint8_t f[113] = { 0 };
#define ROUTE(tx, up, len) dodge_frame_route(mode, true, up, tx, f, len, ap, own)
	f[12] = 8;
	CHECK(ROUTE(false, false, 60) == DODGE_DROP && ROUTE(true, false, 60) == DODGE_DROP);
	CHECK(ROUTE(false, true, 60) == DODGE_IP && ROUTE(true, true, 60) == DODGE_IP);
	CHECK(dodge_frame_route(ANNIBALE_STA_OPEN, true, true, true, f, 60, ap, own) == DODGE_IP);
	memcpy(f, own, 6);
	memcpy(f + 6, ap, 6);
	f[12] = 0x88; f[13] = 0x8e; f[14] = 2; f[17] = 4; f[18] = 3; f[21] = 4;
	CHECK(ROUTE(false, false, 22) == DODGE_EAP);
	CHECK(dodge_frame_route(ANNIBALE_STA_WPA2_PSK, true, false, false, f, 22, ap, own) == DODGE_DROP);
	CHECK(dodge_frame_route(ANNIBALE_STA_OPEN, true, true, false, f, 22, ap, own) == DODGE_DROP);
	for (unsigned i = 0; i < 22; i++) CHECK(ROUTE(false, false, i) == DODGE_DROP);
	f[11] ^= 1;
	CHECK(ROUTE(false, false, 22) == DODGE_DROP);
	f[11] ^= 1;
	f[15] = 3; f[17] = 95;
	CHECK(ROUTE(false, false, 113) == DODGE_KEY && ROUTE(false, false, 112) == DODGE_DROP);
	memcpy(f, ap, 6);
	memcpy(f + 6, own, 6);
	CHECK(ROUTE(true, false, 113) == DODGE_DROP);
	f[15] = 1; f[17] = 0;
	CHECK(ROUTE(true, false, 18) == DODGE_EAP);
	f[11] ^= 1;
	CHECK(ROUTE(true, false, 18) == DODGE_DROP);
	f[11] ^= 1;
	CHECK(dodge_frame_route(mode, false, false, true, f, 18, ap, own) == DODGE_DROP);
	struct dodge_eap_key k = { .version = 1, .length = 64, .cipher = 9 };
	CHECK(dodge_eap_key_valid(&k) && offsetof(struct dodge_eap_key, msk) == 16);
	k.cipher = 7;
	CHECK(!dodge_eap_key_valid(&k));
	k.cipher = 9; k.length = 63;
	CHECK(!dodge_eap_key_valid(&k));
#undef ROUTE
	return 0;
}

/* Drive the real station wait with a deterministic scheduler. No real
 * key material: authorize() only records which branch was taken. */
enum { ENOTCONN = 57, EALREADY = 37, ETIMEDOUT = 60, ECANCELED = 89, ECONNRESET = 54 };
enum { SUCCESS, TIMEOUT, LOST, LEAVE, REPLACE, OFF, DETACH, KEY_FAILURE, CLEAR };
static unsigned scenario, accepted, left, event_count, tick, failed;
static int events[4];
enum { ASKED_SCANS_MOST = 8 };
static struct annibale_sta_scan asked_scans[ASKED_SCANS_MOST];
static unsigned asked_scans_head, asked_scans_count, heard_count;
static const struct annibale_sta_ops *sta_ops;
static bool sta_on, asked_leave, asked_join, asked_power, asked_power_on;
typedef void *event_t;
#define NSEC_PER_SEC 1
#define delay_for_interval(n, unit) ((void)0)
#define THREAD_UNINT 0
#define LCK_SLEEP_DEFAULT 0
#define lck_mtx_lock(p) ((void)0)
#define lck_mtx_unlock(p) ((void)0)
#define thread_wakeup(p) ((void)0)
#define clock_interval_to_deadline(n, unit, out) (*(out) = (n) * (unit))
#define mach_absolute_time() tick
#define absolutetime_to_nanoseconds(t, out) (*(out) = (t) * 1000000000ull)
#define memset_s(p, capacity, value, count) memset(p, value, count)
static void simulated_report(const char *format, ...) __attribute__((format(printf, 1, 2)));
static void simulated_report(const char *format, ...) { (void)format; }
#define annibale_wifi_tell simulated_report
static void drive(void);
#define lck_mtx_sleep_deadline(...) drive()
static void
annibale_apple80211_event(enum annibale_sta_event event, int status)
{
	if (event_count >= 4) failed++;
	else events[event_count++] = event * 1000 + status;
}
#include "../kernel/files/bsd/dev/dodge/dodge_eap.inc"

static void
drive(void)
{
	uint8_t fixture[64] = { 0 };
	uint64_t id = annibale_sta_eap_generation();
	if (!id || annibale_sta_eap_key(id - 1, fixture) != ENOTCONN) failed++;
	tick = 90;
	switch (scenario) {
	case TIMEOUT: break;
	case LOST: dodge_eap.lost = true; break;
	case LEAVE: asked_leave = true; break;
	case REPLACE: asked_join = true; break;
	case OFF: sta_on = false; break;
	case DETACH: sta_ops = NULL; break;
	default:
		if (annibale_sta_eap_key(id, fixture) || annibale_sta_eap_key(id, fixture) != EALREADY) failed++;
		if (scenario == CLEAR && annibale_sta_eap_key(id, NULL)) failed++;
	}
	static const char *const reason[] = { NULL, NULL, "link-lost", "leave", "replacement",
	    "powered-off", "detached", NULL, NULL };
	const char *actual = dodge_eap_stop();
	if (!!actual != !!reason[scenario]) failed++;
	else if (actual) {
		unsigned i = 0;
		while (actual[i] && actual[i] == reason[scenario][i]) i++;
		if (actual[i] != reason[scenario][i]) failed++;
	}
}

static int authorize(const uint8_t *p) { accepted += !!p; return scenario == KEY_FAILURE ? 80 : 0; }
static int leave(void) { left++; return 0; }

static int
sessions(void)
{
	static const struct annibale_sta_ops ops = { .authorize = authorize, .leave = leave };
	for (scenario = SUCCESS; scenario <= CLEAR; scenario++) {
		accepted = left = event_count = tick = 0;
		asked_leave = asked_join = dodge_eap.lost = false;
		sta_on = true; sta_ops = &ops;
		int result = dodge_eap_associated(&ops);
		CHECK(!failed && !annibale_sta_eap_generation() && !dodge_eap.ready);
		CHECK(event_count == 3 && events[0] == ANNIBALE_STA_JOIN_DONE * 1000 &&
		    events[1] == ANNIBALE_STA_LINK * 1000 + 1);
		CHECK(accepted == (scenario == SUCCESS || scenario == KEY_FAILURE));
		CHECK(left == (scenario != SUCCESS));
		if (scenario == SUCCESS) {
			CHECK(!result && events[2] == ANNIBALE_STA_RSN_DONE * 1000);
		} else {
			CHECK(result && events[2] == ANNIBALE_STA_LINK * 1000 + result);
		}
	}
	scenario = SUCCESS;
	tick = event_count = accepted = left = 0;
	asked_scans_head = ASKED_SCANS_MOST - 1;
	asked_scans_count = 2;
	heard_count = 10;
	asked_scans[0].ssid_length = 1;
	CHECK(!dodge_eap_associated(&ops));
	CHECK(!failed && event_count == 4 && events[2] == ANNIBALE_STA_SCAN_DONE * 1000 &&
	    events[3] == ANNIBALE_STA_RSN_DONE * 1000 && asked_scans_count == 1 && asked_scans_head == 0);
	return 0;
}

int
main(void)
{
	int result = networks();
	if (!result) result = scan_schedule();
	if (!result) result = lease();
	if (!result) result = frames();
	if (!result) result = sessions();
	return result;
}
