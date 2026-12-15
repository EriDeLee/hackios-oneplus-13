"""23G90 Apple80211 + Peach station, applied before XNU exports its headers."""
from pathlib import Path
import shutil


def replace_section(file, first, after, replacement):
    text = file.read_text(encoding="utf-8")
    if text.count(first) != 1:
        raise ValueError(f"unexpected {file.name} context: {first!r}")
    a = text.index(first)
    b = text.index(after, a)
    file.write_text(text[:a] + replacement + text[b:], encoding="utf-8")
    return text[a:b]


def patch_apple(apple, change):
    change(apple, '#include <sys/annibale_sta.h>',
           '#include <sys/annibale_sta.h>\n#include <sys/vnode.h>\n#include "dodge_wifi.h"')
    change(apple, 'static const char name[256] = "annibale: ath12k for the WCN7850";',
           'static const char name[256] = "OnePlus 13: ath12k for Peach v2";')
    change(apple, 'EVENT_SCAN_DONE = 10, EVENT_LQM_CHANGED = 39',
           'EVENT_SCAN_DONE = 10, EVENT_RSN_DONE = 20, EVENT_LQM_CHANGED = 39')
    change(apple, '\twhat->dwell_ms = asked->dwell_ms;', r'''	what->dwell_ms = asked->dwell_ms;
	what->specific = asked->scan_type != 1 || asked->name_count || asked->ssid_length ||
	    (memcmp(asked->bssid, "\0\0\0\0\0\0", 6) && memcmp(asked->bssid, "\xff\xff\xff\xff\xff\xff", 6));''')
    change(apple, 'case ANNIBALE_STA_SCAN_DONE:\n\t\tlck_mtx_lock',
           '''case ANNIBALE_STA_RSN_DONE:
\t\tpost(EVENT_RSN_DONE, NULL, 0);
\t\tbreak;
\tcase ANNIBALE_STA_SCAN_DONE:
\t\tlck_mtx_lock''')
    change(apple, '\t\t\tif (now_usec >= requested_usec && now_usec - requested_usec < 20000ULL) {',
           r'''			if (now_usec >= requested_usec)
				annibale_wifi_tell("dodge: Peach association work %llu ms result %d\n",
				    (unsigned long long)((now_usec - requested_usec) / 1000), status);
			if (now_usec >= requested_usec && now_usec - requested_usec < 20000ULL) {''')
    # eapolclient registers a second listener. Keep wifid's filter, avoid
    # replaying link-up on every listener and deliver RSN completion once.
    change(apple, '\tif (!event_allowed(code)) {', '\tif (code != EVENT_RSN_DONE && !event_allowed(code)) {')
    change(apple, '\tproc_selfname(who, sizeof(who));\n\terror = is_set ?',
           '''\tproc_selfname(who, sizeof(who));
\tif (is_set && request->req_type == 564 && !strcmp(who, "eapolclient")) return 0;
\terror = is_set ?''')
    change(apple, '/* how it was joined: open system, then WPA2 with a passphrase */',
           '/* AUTH_TYPE: report the mode of this association */')
    change(apple, '.lower = 1, .upper = 8', '.lower = 1, .upper = dodge_auth_upper(state->security)')
    change(apple, 'if (error == 0) {\n\t\tasked->version = sent->version;',
           '''if (!error && (sent->auth_lower > 0xffff || sent->auth_upper > 0xffff)) error = ENOTSUP;
\tif (error == 0) {
\t\tasked->version = sent->version;''')
    replace_section(apple, '\tif (asked->key_length == 0) {', '\t{\n\t\tclock_sec_t sec = 0;',
                    '''\twhat->security = dodge_wifi_mode(asked->auth_lower, asked->auth_upper,
\t    asked->key_cipher, asked->key_length);
\tif (what->security < 0) {
\t\terror = ENOTSUP;
\t\tgoto out;
\t}
\tif (what->security == ANNIBALE_STA_WPA2_PSK) {
\t\tif (asked->key_cipher == CIPHER_PASSPHRASE) {
\t\t\twhat->passphrase_length = (uint8_t)asked->key_length;
\t\t\tmemcpy(what->passphrase, asked->key, asked->key_length);
\t\t} else {
\t\t\tmemcpy(what->pmk, asked->key, sizeof(what->pmk));
\t\t}
\t}
\tannibale_wifi_tell("dodge: Peach association mode %d\\n", what->security);
''')
    change(apple, '\tcase 5:                                 /* POWERSAVE */\n\t\tsnprintf',
           r'''	case 3: {                               /* CIPHER_KEY: 23G90 eapolclient */
		struct dodge_eap_key key = { 0 };
		if (request->req_len != sizeof(key)) return EINVAL;
		uint64_t generation = annibale_sta_eap_generation();
		if (!generation) return ENOTCONN;
		/* Bind the handoff to the system client's executable, not a
		 * display name or UID (it can drop privileges after launch). */
		vnode_t expected = NULLVP;
		if (vnode_lookup("/System/Library/SystemConfiguration/EAPOLController.bundle/eapolclient",
		    0, &expected, vfs_context_kernel())) return EPERM;
		proc_t p = proc_self();
		vnode_t exe = p ? proc_getexecutablevnode(p) : NULLVP;
		bool trusted = exe && exe == expected;
		if (exe) vnode_put(exe);
		if (p) proc_rele(p);
		vnode_put(expected);
		if (!trusted) return EPERM;
		int error = copyin(request->req_data, &key, sizeof(key));
		if (!error && !dodge_eap_key_valid(&key)) error = ENOTSUP;
		if (!error) error = annibale_sta_eap_key(generation, key.length ? key.msk : NULL);
		memset_s(&key, sizeof(key), 0, sizeof(key));
		return error;
	}
	case 5:                                 /* POWERSAVE */
		snprintf''')


def patch_worker(sta, header, change):
    change(header, '\tbool passive;', '\tbool passive, specific;')
    change(header, '\tint (*scan)(const struct annibale_sta_scan *what);',
           '\tint (*scan)(const struct annibale_sta_scan *what);\n\tvoid (*complete_list)(const struct annibale_sta_scan *what);')
    change(header, 'ANNIBALE_STA_OPEN, ANNIBALE_STA_WPA2_PSK };',
           'ANNIBALE_STA_OPEN, ANNIBALE_STA_WPA2_PSK, ANNIBALE_STA_WPA2_EAP };')
    change(header, 'struct annibale_sta_state {', 'struct annibale_sta_state {\n\tint security;')
    change(header, 'int (*leave)(void);', '''/* EINPROGRESS from enterprise join: associated, EAPOL only. */
\tint (*authorize)(const uint8_t *pmk);
\tint (*leave)(void);''')
    change(header, '};\n\n#ifdef KERNEL', '\tANNIBALE_STA_RSN_DONE,\n};\n\n#ifdef KERNEL')
    change(header, 'int      annibale_sta_ask_leave(void);',
           '''uint64_t annibale_sta_eap_generation(void);
int      annibale_sta_eap_key(uint64_t generation, const uint8_t *msk);
int      annibale_sta_ask_leave(void);''')
    change(header, '#ifdef KERNEL\n/* ---- the station side ---- */',
           'bool lx_os_scan_pending_control(void);\nbool lx_os_scan_pending_work(void);\n\n#ifdef KERNEL\n/* ---- the station side ---- */')
    change(sta, 'static void\nheard_one(', '''#include "dodge_eap.inc"

bool
lx_os_scan_pending_control(void)
{
\tlck_mtx_lock(&sta_lock);
\tbool pending = !sta_ops || !sta_on || asked_leave || asked_join;
\tlck_mtx_unlock(&sta_lock);
\treturn pending;
}

bool
lx_os_scan_pending_work(void)
{
\tlck_mtx_lock(&sta_lock);
\tbool pending = !sta_ops || !sta_on || asked_power || asked_leave || asked_join || asked_scans_count;
\tlck_mtx_unlock(&sta_lock);
\treturn pending;
}

static void
heard_one(''')
    # Keep sta_calls set through this optional tail so detach cannot
    # free the driver. The next request publishes the merged AP cache.
    change(sta, '\t\t\tannibale_apple80211_event(ANNIBALE_STA_SCAN_DONE, error);',
           '''\t\t\tannibale_apple80211_event(ANNIBALE_STA_SCAN_DONE, error);
\t\t\tif (!error && ops->complete_list && !lx_os_scan_pending_work())
\t\t\t\tops->complete_list(&scan);''')
    # Leave pending acknowledgements in order: join takes priority over
    # scans, which can then use the results while en0 starts DHCP.
    change(sta, 'while (sta_ops == ops && !asked_leave && !asked_power) {',
           'while (sta_ops == ops && !asked_leave && !asked_power && !asked_join) {')
    change(sta, '\tasked_join = true;\n\tasked_scans_count = 0;\n\tasked_leave = false;',
           '\tasked_join = true;\n\tasked_leave = false;')
    change(sta, '\t\t\tjoin = asked_join_what;', '\t\t\tjoin = asked_join_what;\n\t\t\tdodge_eap.lost = false;')
    change(sta, '\tannibale_apple80211_event(ANNIBALE_STA_LINK, error != 0 ? error : ECONNRESET);',
           '''\tlck_mtx_lock(&sta_lock);
\tdodge_eap.lost = true;
\tbool waiting = dodge_eap.waiting;
\tlck_mtx_unlock(&sta_lock);
\tthread_wakeup((event_t)&sta_ops);
\tif (!waiting) annibale_apple80211_event(ANNIBALE_STA_LINK, error != 0 ? error : ECONNRESET);''')
    change(sta, '\t\t\terror = ops->join(&join);\n\t\t\tfor (unsigned r = 0; r < 2 && error != 0 && sta_wait_for_join_retry(ops); r++) {',
           '''\t\t\tbool enterprise = join.security == ANNIBALE_STA_WPA2_EAP;
\t\t\terror = ops->join(&join);
\t\t\tbool reported = enterprise && error == EINPROGRESS && ops->authorize;
\t\t\tif (reported) error = dodge_eap_associated(ops);
\t\t\tfor (unsigned r = 0; !enterprise && r < 2 && (error == ETIMEDOUT || error == EBUSY) &&
\t\t\t    sta_wait_for_join_retry(ops); r++) {''')
    # The system owns enterprise reauthentication. No native EAP result,
    # open SSID or campus autojoin policy goes into wifi.standing.
    replace_section(sta, '\t\t\tlck_mtx_lock(&sta_lock);\n\t\t\tif (error == 0) {\n\t\t\t\tstanding = join;',
                    '\t\t\tbzero(&join, sizeof(join));',
                    '''\t\t\tif (!error && join.security == ANNIBALE_STA_WPA2_PSK) {
\t\t\t\tlck_mtx_lock(&sta_lock);
\t\t\t\tstanding = join;
\t\t\t\tlck_mtx_unlock(&sta_lock);
\t\t\t\tsta_save_standing(&join);
\t\t\t}
''')
    change(sta, '\t\t\tannibale_apple80211_event(ANNIBALE_STA_JOIN_DONE, error);\n\t\t\tif (error == 0) {',
           '''\t\t\tif (!reported) annibale_apple80211_event(ANNIBALE_STA_JOIN_DONE, error);
\t\t\tif (!reported && error == 0) {''')
    change(sta, 'if (error != 0 && fallback.ssid_length != 0 && !asked_join',
           'if (!enterprise && error != 0 && fallback.ssid_length != 0 && !asked_join')


def patch_queue(lx, change):
    # The native supplicant needs active media. During its handshake,
    # reject ordinary traffic before it can queue behind authentication.
    change(lx, '#include <sys/annibale_sta.h>', '#include <sys/annibale_sta.h>\n#include "dodge_wifi.h"')
    change(lx, 'struct lx_frame {\n\tuint16_t length;',
           'struct lx_frame {\n\tuint32_t generation;\n\tuint16_t length;')
    change(lx, 'static uint64_t lx_queue_dropped;',
           'static uint64_t lx_queue_dropped;\nstatic uint32_t lx_generation;\nstatic int lx_port;')
    change(lx, '\t\tlck_mtx_unlock(&lx_queue_lock);\n\t\tlx_transmit(frame->bytes, frame->length);',
           '''\t\tbool active = lx_port && frame->generation == lx_generation;
\t\tlck_mtx_unlock(&lx_queue_lock);
\t\tbool eap = frame->length >= 18 && frame->bytes[12] == 0x88 && frame->bytes[13] == 0x8e;
\t\tint tx_error = active ? lx_transmit(frame->bytes, frame->length) : ENETDOWN;
\t\tif (eap) {
\t\t\tstatic unsigned reports;
\t\t\tif (reports++ < 48)
\t\t\t\tannibale_wifi_tell("dodge: en0 EAP TX type %u result %d\\n", (unsigned)frame->bytes[15], tx_error);
\t\t\tmemset_s(frame->bytes, sizeof(frame->bytes), 0, frame->length);''')
    change(lx, '\t\tlck_mtx_lock(&lx_queue_lock);\n\t\tlx_queue_out++;',
           '''\t\t} else {
\t\t\tunsigned stage = dodge_dhcp_stage(frame->bytes, frame->length, true);
\t\t\tif (stage) annibale_wifi_tell("dodge: en0 DHCP TX stage %u result %d\\n", stage, tx_error);
\t\t}
\t\tlck_mtx_lock(&lx_queue_lock);
\t\tlx_queue_out++;''')
    change(lx, '\tframe->length = (uint16_t)length;', '''\tif (!lx_port || (lx_port == 2 && (length < 18 || frame->bytes[12] != 0x88 || frame->bytes[13] != 0x8e))) {
\t\tlck_mtx_unlock(&lx_queue_lock);
\t\treturn false;
\t}
\tframe->generation = lx_generation;
\tframe->length = (uint16_t)length;''')
    change(lx, '\t\tannibale_net_link_state(up != 0);',
           '''\t\tlck_mtx_lock(&lx_queue_lock);
\t\tif (!up) lx_generation++;
\t\tlx_port = up;
\t\tlck_mtx_unlock(&lx_queue_lock);
\t\tannibale_net_link_state(up != 0);''')
    change(lx, '\t\tannibale_net_input(frame, length);',
           '''\t\tunsigned stage = dodge_dhcp_stage(frame, (unsigned)length, false);
\t\tif (stage) annibale_wifi_tell("dodge: en0 DHCP RX stage %u\\n", stage);
\t\tif (length >= 18 && frame[12] == 0x88 && frame[13] == 0x8e) {
\t\t\tstatic unsigned reports;
\t\t\tif (reports++ < 48) annibale_wifi_tell("dodge: en0 EAP RX type %u\\n", (unsigned)frame[15]);
\t\t}
\t\tannibale_net_input(frame, length);''')


def patch_frames(rx, header, change):
    # en0 and IOKit are published before the firmware is ready. Use their
    # address on the station too, even if Peach provides a nonzero default.
    # Leave the firmware's permanent address intact.
    change(rx, '\tmemcpy(vif->addr, hw->wiphy->perm_addr, ETH_ALEN);\n\tmemcpy(vif->bss_conf.addr, hw->wiphy->perm_addr, ETH_ALEN);',
           '''\tif (!lx_os_radio_address(vif->addr)) {
\t\tmemcpy(vif->addr, hw->wiphy->perm_addr, ETH_ALEN);
\t} else {
\t\tlx_tell("dodge: Peach station follows en0, firmware differs %u\\n",
\t\t    (unsigned)(memcmp(vif->addr, hw->wiphy->perm_addr, ETH_ALEN) != 0));
\t}
\tmemcpy(vif->bss_conf.addr, vif->addr, ETH_ALEN);''')
    change(rx, 'ethernet ? length : header + 8 + length - 12', 'ethernet ? length : dodge_wifi_length(header, length)')
    change(header, '#include "lx_wpa.h"', '#include "lx_wpa.h"\n#include "dodge_wifi.h"')
    change(header, '\tstruct lx_wpa wpa;', '''\tstruct lx_wpa wpa;
\tint security;
\tuint8_t wanted_peer[ETH_ALEN];
\tbool selecting, port_active, eap_control, accept_keys, processing_key;
\tunsigned port_users;''')
    change(rx, 'length - 36 <= ELEMENTS_MOST && radio->sta == NULL) {',
           '''length - 36 <= ELEMENTS_MOST && radio->sta == NULL && radio->selecting &&
\t    (is_zero_ether_addr(radio->wanted_peer) || !memcmp(radio->wanted_peer, frame + 16, ETH_ALEN)) &&
\t    dodge_wifi_compatible(radio->security, frame[34] | frame[35] << 8, elements, length - 36)) {''')
    replace_section(rx, 'static void\nethernet_received(', '/*\n * A management frame from the access point',
                    '#include "dodge_peach_port.inc"\n\n')
    change(rx, '\t\tif (radio->joined) {\n\t\t\tradio->joined = false;',
           '''\t\tlx_os_lock();
\t\tbool was_up = radio->joined || radio->eap_control;
\t\tradio->joined = radio->port_active = radio->eap_control = false;
\t\tradio->answer = ANSWER_GONE;
\t\tlx_os_wakeup(&radio->handshake);
\t\tlx_os_unlock();
\t\tif (was_up) {''')


def patch_scans(src, change):
    rx = src / 'lx_80211.c'
    header = src / 'lx_80211.h'
    join = src / 'lx_join.c'
    change(header, '#include "dodge_wifi.h"', '#include "dodge_wifi.h"\n#include "dodge_scan.h"')
    change(header, '\tunsigned port_users;', '\tunsigned port_users;\n\tstruct dodge_scan_history scans;')
    change(join, 'if (!(has->channels[i].flags & IEEE80211_CHAN_DISABLED)) {',
           '''if (dodge_scan_channel(has->channels[i].center_freq) &&
\t\t\t    !(has->channels[i].flags & IEEE80211_CHAN_DISABLED)) {''')
    change(join, 'attempt < 3 && !target->found', 'attempt < 2 && !target->found')
    change(join, 'in three scans', 'in two scans')
    change(join, '\t\tlx_scan(radio, name, name_length, false, NULL);',
           '''\t\tif (lx_scan(radio, name, name_length, false, NULL) == ECANCELED) {
\t\t\tlx_os_lock();
\t\t\tradio->selecting = false;
\t\t\tlx_os_unlock();
\t\t\treturn ECANCELED;
\t\t}''')
    # A completed sweep ages the AP list, but a user can tap a network
    # after a long idle with no intervening sweep. Match the same 60 s cap.
    change(join, '\tvif = radio->vif;\n\tlx_os_lock();\n\tfor (unsigned i = 0; i < radio->heard_count; i++) {',
           '''\tvif = radio->vif;
\tlx_os_lock();
\tuint64_t selected_at = lx_os_nanoseconds();
\tfor (unsigned i = 0; i < radio->heard_count; i++) {''')
    change(join, '\tif (network->name_length == name_length && memcmp(network->name, name, name_length) == 0',
           '''\tif (dodge_scan_fresh(selected_at, network->last, 60) &&
\t\t    network->name_length == name_length && memcmp(network->name, name, name_length) == 0''')
    change(rx, '\tnetwork->times++;\n\tnetwork->last = lx_os_nanoseconds();',
           '''\tbool new_sweep = network->last < radio->scans.started;
\tif (new_sweep) network->says_channel = 0;
\tnetwork->times++;
\tnetwork->last = lx_os_nanoseconds();''')
    change(rx, '\tif (signal > network->signal) {', '\tif (new_sweep || signal > network->signal) {')
    change(rx, '\tradio->vif_memory = NULL;',
           '''\tradio->vif_memory = NULL;
\tbzero(&radio->scans, sizeof(radio->scans));
\tradio->heard_count = 0;''')
    change(rx, '\tint channels = 0, ret;', '''\tint channels = 0, ret;
\tbool ordinary = what && !what->specific && !name_length && !quiet && !what->dwell_ms;
\tbool filling = radio->scans.filling;
\tbool fallback = false, retried = false, longer = false;
\tbool reused = false, cancelled = false;
\tuint64_t now = lx_os_nanoseconds();
\tradio->scans.remainder = false;''')
    change(rx, '\trequest->req.wiphy = hw->wiphy;', '''\trequest->req.wiphy = hw->wiphy;
select_channels:
\trequest->req.n_channels = 0;
\tstruct dodge_scan_band five = { 0 };''')
    change(rx, '\t\t\tif (wanted && !(has->channels[i].flags & IEEE80211_CHAN_DISABLED)) {',
           '''\t\t\tif (has->channels[i].flags & IEEE80211_CHAN_DISABLED) continue;
\t\t\tdodge_scan_note(&five, has->channels[i].center_freq, wanted,
\t\t\t    (has->channels[i].flags & (IEEE80211_CHAN_RADAR | IEEE80211_CHAN_NO_IR)) != 0);
\t\t\tif (wanted && dodge_scan_channel(has->channels[i].center_freq)) {''')
    change(rx, '\tif (request->req.n_channels == 0) {\n\t\tkfree(request);',
           r'''	bool broad = ordinary && dodge_scan_whole_band(&five);
	unsigned eligible = request->req.n_channels, deferred = 0, selected = 0;
	lx_os_lock();
	bool joined = radio->joined, results = radio->heard_count != 0;
	uint64_t joined_at = radio->joined_at;
	lx_os_unlock();
	if (filling && (!broad || joined || lx_os_scan_pending_work())) {
		kfree(request);
		return ECANCELED;
	}
	for (unsigned i = 0; i < eligible; i++) {
		unsigned mhz = request->req.channels[i]->center_freq;
		bool slow = mhz >= 5000 &&
		    (request->req.channels[i]->flags & (IEEE80211_CHAN_RADAR | IEEE80211_CHAN_NO_IR)) != 0;
		if ((fallback || filling) && !slow) continue;
		if (filling && dodge_scan_fresh(now, radio->scans.seen[dodge_scan_channel(mhz)], 20)) continue;
		enum dodge_scan_action action = dodge_scan_action(&radio->scans, mhz, slow,
		    ordinary && !fallback && !filling, broad, joined, joined_at, results, now);
		if (action == DODGE_REUSE) reused = true;
		if (action == DODGE_SKIP) deferred++;
		if (action == DODGE_VISIT) request->req.channels[selected++] = request->req.channels[i];
	}
	request->req.n_channels = selected;
	bool cold_24 = !fallback && !retried && dodge_scan_cold_24(&five, selected,
	    ordinary, joined, radio->scans.started);
	if (broad && !filling) {
		static unsigned reports;
		if (reports++ < 32)
			lx_tell("dodge: Peach list eligible %u visit %u deferred %u fallback %u\n",
			    eligible, selected, deferred, (unsigned)fallback);
	}
	if (request->req.n_channels == 0) {
		kfree(request);
		if (reused) {
			/* Give the asynchronous request time to return before SCAN_DONE. */
			lx_pause_ms(25);
			radio->frames = 0;
			lx_tell("dodge: Peach recent results, %u access points\n", radio->heard_count);
			return 0;
		}''')
    change(rx, '\tif (what != NULL && what->dwell_ms != 0) {',
           '''\t/* On an empty cold 2.4 abort use the stock active dwell (50 ms)
\t * for just its one retry. The ordinary 25 ms override excludes
\t * nonzero duration. Leave caller-specified dwell untouched. */
\tif (longer) request->req.duration = 50;
\tif (what != NULL && what->dwell_ms != 0) {''')
    change(rx, '\tradio->scan = 1;', '\tradio->scans.started = began;\n\tradio->scan = 1;')
    # A foreground join should not wait for the rest of a 10-second
    # firmware scan. Cancel through ath12k, with neither lock held on entry.
    change(rx, '\t\t\tlx_os_sleep(&radio->scan, 100 * 1000000ull);',
           '''\t\t\tlx_os_sleep(&radio->scan, 40 * 1000000ull);
\t\t\tif (radio->scan == 1 && radio->ops->cancel_hw_scan && (what || radio->selecting)) {
\t\t\t\tlx_os_unlock();
\t\t\t\tbool pending = filling ? lx_os_scan_pending_work() : lx_os_scan_pending_control();
\t\t\t\tlx_os_lock();
\t\t\t\tif (pending && radio->scan == 1) { cancelled = true; break; }
\t\t\t}''')
    # Only a completed driver abort, before the host's timeout/cancel path.
    # The firmware's country update can change the allowed set. Rebuild
    # from wiphy and the original request, then report one result to iOS.
    change(rx, '\t\tsay_heard(radio);\n\t\tif (radio->scan == 1',
           r'''		if (cold_24 && !cancelled && radio->scan == 3 &&
		    lx_os_nanoseconds() - began < 1000000000ull && !lx_os_scan_pending_control()) {
			lx_os_lock();
			bool stable = radio->registered && !radio->applying && !radio->joined;
			longer = true;
			for (unsigned i = 0; i < radio->heard_count; i++)
				if (radio->heard[i].frequency < 5000 && radio->heard[i].last >= began) longer = false;
			lx_os_unlock();
			if (stable) {
				now = lx_os_nanoseconds();
				lx_tell("dodge: Peach cold 2.4 retry after %llu ms dwell %u\n",
				    (unsigned long long)((now - began) / 1000000), longer ? 50u : 25u);
				retried = true;
				reused = false;
				goto select_channels;
			}
		}
		if (radio->scan != 1) say_heard(radio);
		if (radio->scan == 1''')
    change(rx, '\tkfree(request);\n\treturn (ret != 0 ? -ret : radio->scan == 2 ? 0 : ETIMEDOUT);',
           '''\tif (!ret && !cancelled && radio->scan == 2 && ordinary) {
\t\tnow = lx_os_nanoseconds();
\t\tfor (unsigned i = 0; i < request->req.n_channels; i++) {
\t\t\tunsigned index = dodge_scan_channel(request->req.channels[i]->center_freq);
\t\t\tif (index) radio->scans.seen[index] = now;
\t\t}
\t\tif (broad && !filling) radio->scans.last_list = now;
\t\t/* An empty fast 5 GHz sweep must not hide a passive-only site.
\t\t * Finish the slow part on this worker, with just one SCAN_DONE.
\t\t * Never use a 2.4 GHz beacon as evidence of a populated 5 GHz band. */
\t\tif (deferred && !fallback && !joined) {
\t\t\tbool populated = false;
\t\t\tlx_os_lock();
\t\t\tfor (unsigned i = 0; i < radio->heard_count && !populated; i++)
\t\t\t\tpopulated = radio->heard[i].frequency >= 5000 &&
\t\t\t\t    dodge_scan_fresh(now, radio->heard[i].last, 2);
\t\t\tlx_os_unlock();
\t\t\tif (populated) {
\t\t\t\tradio->scans.remainder = true;
\t\t\t} else if (!lx_os_scan_pending_control()) {
\t\t\t\tfallback = true;
\t\t\t\treused = false;
\t\t\t\tgoto select_channels;
\t\t\t}
\t\t}
\t}
\tkfree(request);
\tif (cancelled) {
\t\tlx_tell("dodge: Peach scan yielded to connection control\\n");
\t\treturn ECANCELED;
\t}
\treturn (ret != 0 ? -ret : radio->scan == 2 ? 0 : ETIMEDOUT);''')
    change(join, 'static void\nboundary_heard(', r'''/* The station thread has already published the fast list. Finish
 * only its deferred frequencies, using the same original request.
 * No extra completion, client-visible list mutation or recurring work. */
static void
dodge_complete_list(const struct annibale_sta_scan *what)
{
	struct lx_radio *radio = the_radio;
	if (!radio || !radio->scans.remainder) return;
	radio->scans.remainder = false;
	if (!radio->registered || !radio->vif || radio->joined || radio->sta ||
	    radio->joining || radio->selecting || radio->eap_control || radio->applying ||
	    !radio->ops->cancel_hw_scan || !what || what->specific || what->passive ||
	    what->ssid_length || what->dwell_ms || lx_os_scan_pending_work()) return;
	unsigned long long began = lx_os_nanoseconds();
	radio->scans.filling = true;
	int error = lx_scan(radio, what->ssid, 0, false, what);
	radio->scans.filling = false;
	lx_tell("dodge: Peach list remainder result %d in %llu ms\n",
	    error, (lx_os_nanoseconds() - began) / 1000000ull);
}

static void
boundary_heard(''')
    change(join, '\t.scan = boundary_scan,', '\t.scan = boundary_scan,\n\t.complete_list = dodge_complete_list,')


def patch_dwell(kdir, change):
    mac = kdir / 'xnu-deps/build/ath12k/src/ath12k/mac.c'
    # Linux 7.0.14 does not use req->duration here. Keep passive/DFS
    # listening, per-request timings and directed discovery at stock dwell.
    anchor = '\tath12k_wmi_start_scan_init(ar, arg);\n\targ->vdev_id = arvif->vdev_id;\n\targ->scan_id = ATH12K_SCAN_ID;\n\n\tif (req->ie_len)'
    change(mac, anchor, anchor.replace('\n\n\tif (req->ie_len)', '''
\tif (req->n_ssids == 1 && !req->ssids[0].ssid_len && !req->duration)
\t\targ->dwell_time_active = 25;

\tif (req->ie_len)'''))


def patch_join(join, change):
    change(join, 'memcpy(boundary.address, radio->wiphy->perm_addr, ETH_ALEN);',
           'memcpy(boundary.address, radio->vif->addr, ETH_ALEN);')
    change(join, 'request_elements(struct lx_radio *radio, uint8_t *out, unsigned group_cipher)',
           'request_elements(struct lx_radio *radio, uint8_t *out)')
    replace_section(join, '\tradio->rsn[0] = 48;', '\tif (lx_element(target->elements, target->elements_length, 45)',
                    '''\tradio->wpa.rsn_length = dodge_wifi_rsn(radio->security, radio->rsn);
\tmemcpy(at, radio->rsn, radio->wpa.rsn_length);
\tat += radio->wpa.rsn_length;
''')
    replace_section(join, '/*\n * What kind of protection the access point offers', '/* A key for the driver', '')
    change(join, '\tif (radio->joined) {\n\t\tradio->joined = false;\n\t\tlx_os_net_link(0);\n\t}',
           '''\tlx_os_lock();
\tbool was_up = radio->joined || radio->eap_control;
\tradio->joined = radio->port_active = radio->eap_control = radio->accept_keys = false;
\twhile (radio->port_users) lx_os_sleep(&radio->port_users, 1000000ull);
\tradio->pending_eapol_len = 0;
\texplicit_bzero(radio->pending_eapol, sizeof(radio->pending_eapol));
\tlx_os_unlock();
\tif (was_up) lx_os_net_link(0);''')
    change(join, '\tconst char *obstacle;\n\tunsigned long long began;\n\tunsigned group_cipher = 0, length;',
           '\tunsigned length;')
    replace_section(join, '\tif (what->security != ANNIBALE_STA_WPA2_PSK) {', '\tif (radio->sta != NULL && radio->joined',
                    '''\tif (what->security != ANNIBALE_STA_OPEN && what->security != ANNIBALE_STA_WPA2_EAP &&
\t    what->security != ANNIBALE_STA_WPA2_PSK) return ENOTSUP;
''')
    change(join, 'radio->sta != NULL && radio->joined && radio->want_length == name_length',
           'radio->sta != NULL && radio->joined && radio->security == what->security && radio->want_length == name_length')
    change(join, '\tmemcpy(radio->want, name, name_length);',
           '''\tradio->security = what->security;
\tmemcpy(radio->wanted_peer, what->bssid, ETH_ALEN);
\tmemcpy(radio->want, name, name_length);''')
    change(join, '(!target->found || network->signal > target->signal)) {',
           '''(!target->found || network->signal > target->signal) &&
\t\t    dodge_wifi_compatible(what->security, network->capability, network->elements, network->elements_length)) {''')
    change(join, '\tlx_os_unlock();\n\tfor (unsigned attempt = 0; attempt < 3 && !target->found; attempt++) {',
           '''\tradio->selecting = !target->found;
\tlx_os_unlock();
\tfor (unsigned attempt = 0; attempt < 3 && !target->found; attempt++) {''')
    change(join, '\tif (!target->found) {\n\t\tlx_tell("lx: THE NETWORK',
           '''\tlx_os_lock();
\tradio->selecting = false;
\tlx_os_unlock();
\tif (!target->found) {
\t\tlx_tell("lx: THE NETWORK''')
    replace_section(join, '\tobstacle = protection(target, &group_cipher);',
                    '\tmemcpy(radio->wpa.own, vif->addr, ETH_ALEN);',
                    '''\tif (!channel || (channel->flags & IEEE80211_CHAN_DISABLED) ||
\t    !dodge_wifi_compatible(what->security, target->capability, target->elements, target->elements_length))
\t\treturn ENOTSUP;
\tlx_tell("dodge: Peach matched %s at %u MHz\\n", what->security == ANNIBALE_STA_OPEN ?
\t    "open" : what->security == ANNIBALE_STA_WPA2_EAP ? "802.1X" : "WPA2 personal", channel->center_freq);
\tbzero(&radio->wpa, sizeof(radio->wpa));
\tif (what->security == ANNIBALE_STA_WPA2_PSK) {
\t\tif (what->passphrase_length)
\t\t\tlx_wpa_pmk(what->passphrase, what->passphrase_length, name, name_length, radio->wpa.pmk);
\t\telse
\t\t\tmemcpy(radio->wpa.pmk, what->pmk, sizeof(radio->wpa.pmk));
\t}
''')
    replace_section(join, '\tradio->wpa.rsn_length = 22;', '\t/* the access point\'s address, and its channel',
                    '''\tradio->handshake = LX_WPA_NOTHING;
\tradio->eapol = 0;
\tradio->pending_eapol_len = 0;

''')
    change(join, '\t/* association: what we can do, and that we want its protection */',
           '''\t/* Allow early EAPOL-Key to be queued, never data. */
\tlx_os_lock();
\tradio->port_active = true;
\tlx_os_unlock();''')
    change(join, '0x01 | 0x10 | (target->capability & 0x20)',
           '0x01 | (target->capability & 0x30)')
    change(join, 'request_elements(radio, frame + 4, group_cipher)', 'request_elements(radio, frame + 4)')
    # One authorization path for all three modes. Enterprise resumes here
    # on the station thread only after the native supplicant supplies a key.
    handshake = replace_section(join, '\tlx_pause_ms(25);', 'out:\n\tstation_leave(radio);',
                                '''\tif (radio->security == ANNIBALE_STA_WPA2_EAP) {
\t\tlx_os_lock();
\t\tif (!radio->port_active || radio->answer == ANSWER_GONE) {
\t\t\tlx_os_unlock();
\t\t\terror = ECONNRESET;
\t\t\tgoto out;
\t\t}
\t\tradio->eap_control = true;
\t\tlx_os_unlock();
\t\tlx_os_net_link(2);
\t\tlx_tell("dodge: Peach 802.1X control port active\\n");
\t\treturn EINPROGRESS;
\t}
\terror = station_authorize(radio);
\tif (!error) return 0;
''')
    helper = '''static int
station_authorize(struct lx_radio *radio)
{
\tstruct lx_target *target = &radio->target;
\tunsigned long long began;
\tint ret = 0, error;

\tif (radio->security == ANNIBALE_STA_OPEN) goto authorize;
''' + handshake + '''out:
\treturn error;
}

static int
boundary_authorize(const uint8_t *pmk)
{
\tstruct lx_radio *radio = the_radio;
\tif (!radio || radio->security != ANNIBALE_STA_WPA2_EAP || !radio->eap_control ||
\t    radio->reached != IEEE80211_STA_ASSOC || radio->answer == ANSWER_GONE) return ENOTCONN;
\tmemcpy(radio->wpa.pmk, pmk, sizeof(radio->wpa.pmk));
\tint error = station_authorize(radio);
\tradio->last_error = error;
\treturn error;
}

'''
    anchor = '/*\n * Join the network of that name'
    change(join, anchor, helper + anchor)
    change(join, '\tif (radio->pending_eapol_len != 0) {',
           '''\tradio->accept_keys = true;
\tif (radio->pending_eapol_len != 0) {
\t\tradio->processing_key = true;''')
    change(join, '\t\tlx_handshake_message(radio, pending, pending_len);',
           '''\t\tlx_handshake_message(radio, pending, pending_len);
\t\texplicit_bzero(pending, sizeof(pending));
\t\tlx_os_lock();
\t\tradio->processing_key = false;
\t\tlx_os_unlock();''')
    change(join, '\tif (ret != 0 || (ret = station_state(radio, IEEE80211_STA_ASSOC, IEEE80211_STA_AUTHORIZED)) != 0) {',
           '''authorize:
\tif (radio->answer == ANSWER_GONE || !radio->port_active) return ECONNRESET;
\tif (ret != 0 || (ret = station_state(radio, IEEE80211_STA_ASSOC, IEEE80211_STA_AUTHORIZED)) != 0) {''')
    change(join, '\tradio->joined = true;\n\tlx_os_net_link(1);',
           '''\tlx_os_lock();
\tif (!radio->port_active || radio->answer == ANSWER_GONE) {
\t\tlx_os_unlock();
\t\treturn ECONNRESET;
\t}
\tradio->joined = true;
\tradio->eap_control = false;
\tlx_os_unlock();
\tlx_os_net_link(1);''')
    change(join, '\tif (radio == NULL || !radio->joined) {\n\t\treturn (ENETDOWN);\n\t}\n'
           '\treturn (lx_ethernet_send(radio, frame, (unsigned)length) ? 0 : ENOBUFS);',
           '''\tif (!radio || length > 1514) return ENETDOWN;
\tlx_os_lock();
\tenum dodge_frame_route route = dodge_frame_route(radio->security, radio->eap_control,
\t    radio->joined, true, frame, (unsigned)length, radio->target.address, radio->wpa.own);
\tif (route != DODGE_IP && route != DODGE_EAP) {
\t\tbool control = length >= 18 && frame[12] == 0x88 && frame[13] == 0x8e;
\t\tbool source_ok = control && !memcmp(frame + 6, radio->wpa.own, ETH_ALEN);
\t\tbool peer_ok = control && !memcmp(frame, radio->target.address, ETH_ALEN);
\t\tlx_os_unlock();
\t\tif (control) {
\t\t\tstatic unsigned reports;
\t\t\tif (reports++ < 8) lx_tell("dodge: EAP TX rejected local %u peer %u\\n",
\t\t\t    (unsigned)source_ok, (unsigned)peer_ok);
\t\t}
\t\treturn ENETDOWN;
\t}
\tradio->port_users++;
\tlx_os_unlock();
\tbool sent = lx_ethernet_send(radio, frame, (unsigned)length);
\tlx_os_lock();
\tradio->port_users--;
\tlx_os_unlock();
\treturn sent ? 0 : ENOBUFS;''')
    change(join, 'if (error == EAUTH && radio->handshake',
           'if (what->security == ANNIBALE_STA_WPA2_PSK && error == EAUTH && radio->handshake')
    change(join, '\tradio->last_error = error;\n\tradio->joining = false;',
           '\tradio->last_error = error == EINPROGRESS ? 0 : error;\n\tradio->joining = false;')
    change(join, 'state->phase = radio->joined ? ANNIBALE_STA_JOINED',
           'state->security = radio->security;\n\tstate->phase = radio->joined || radio->eap_control ? ANNIBALE_STA_JOINED')
    change(join, 'if ((radio->joined || radio->joining) && radio->target.found)',
           'if ((radio->joined || radio->eap_control || radio->joining) && radio->target.found)')
    change(join, '\t.join = boundary_join,', '\t.join = boundary_join,\n\t.authorize = boundary_authorize,')


def patch_station(kdir: Path, repo: Path, change):
    files = repo / "kernel/files/bsd/dev/dodge"
    bsd = kdir / "xnu/files/bsd"
    ann = bsd / "dev/annibale"
    shutil.copy2(files / "dodge_wifi.h", ann)
    shutil.copy2(files / "dodge_eap.inc", ann)
    patch_apple(ann / "annibale_apple80211.c", change)
    patch_worker(ann / "annibale_sta.c", bsd / "sys/annibale_sta.h", change)
    patch_queue(ann / "annibale_lx.c", change)


def patch_peach(kdir: Path, change):
    files = Path(__file__).resolve().parents[1] / "kernel/files/bsd/dev/dodge"
    src = kdir / "wifi/lx/src"
    shutil.copy2(files / "dodge_wifi.h", src)
    shutil.copy2(files / "dodge_scan.h", src)
    shutil.copy2(files / "dodge_peach_port.inc", src)
    patch_frames(src / "lx_80211.c", src / "lx_80211.h", change)
    patch_join(src / "lx_join.c", change)
    patch_scans(src, change)
