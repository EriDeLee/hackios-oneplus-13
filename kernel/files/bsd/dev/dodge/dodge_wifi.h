/* Shared by the 23G90 Apple80211 endpoint and the Peach station.
 * Only the ordinary WPA2 CCMP suites supported by the radio's key path.
 * No SSID policy: use the mode requested by iOS AND advertised by the AP. */
#ifndef DODGE_WIFI_H
#define DODGE_WIFI_H

enum { DODGE_AUTH_OPEN = 0, DODGE_AUTH_EAP = 4, DODGE_AUTH_PSK = 8 };

static inline int
dodge_wifi_mode(unsigned lower, unsigned upper, unsigned cipher, unsigned length)
{
	if (lower > 1) return -1;
	if (upper == DODGE_AUTH_OPEN && !length) return ANNIBALE_STA_OPEN;
	if (upper == DODGE_AUTH_EAP && !length) return ANNIBALE_STA_WPA2_EAP;
	if (upper == DODGE_AUTH_PSK && ((cipher == 10 && length >= 8 && length <= 63) ||
	    (cipher == 6 && length == 32))) return ANNIBALE_STA_WPA2_PSK;
	return -1;
}

static inline unsigned
dodge_auth_upper(int mode)
{
	return mode == ANNIBALE_STA_WPA2_EAP ? DODGE_AUTH_EAP :
	    mode == ANNIBALE_STA_WPA2_PSK ? DODGE_AUTH_PSK : DODGE_AUTH_OPEN;
}

/* Apple80211Set(CIPHER_KEY) from the main 23G90 eapolclient supplicant.
 * Cipher 7 names a different (preauthentication) BSSID; never consume it. */
struct dodge_eap_key {
	uint32_t version, length, cipher;
	uint16_t flags, index;
	uint8_t msk[64], rest[68];
};
_Static_assert(sizeof(struct dodge_eap_key) == 148, "23G90 CIPHER_KEY");

static inline bool
dodge_eap_key_valid(const struct dodge_eap_key *key)
{
	return key->version == 1 && key->cipher == 9 && key->flags == 0 && key->index == 0 &&
	    (key->length == 0 || key->length == sizeof(key->msk));
}

static inline bool
dodge_has_suite(const uint8_t **cursor, unsigned *left, uint8_t suite)
{
	const uint8_t *p = *cursor;
	if (*left < 2) return false;
	unsigned count = p[0] | (unsigned)p[1] << 8;
	if (!count || count > (*left - 2) / 4) return false;
	*left -= 2 + 4 * count;
	p += 2;
	bool found = false;
	for (; count; count--, p += 4)
		found |= p[0] == 0 && p[1] == 0x0f && p[2] == 0xac && p[3] == suite;
	*cursor = p;
	return found;
}

static inline bool
dodge_wifi_compatible(int mode, unsigned capability, const uint8_t *elements, unsigned length)
{
	const uint8_t *rsn = NULL;
	unsigned n = 0;
	if (mode != ANNIBALE_STA_OPEN && mode != ANNIBALE_STA_WPA2_PSK &&
	    mode != ANNIBALE_STA_WPA2_EAP) return false;
	if (!!(capability & 0x10) != (mode != ANNIBALE_STA_OPEN)) return false;
	while (length) {
		if (length < 2 || elements[1] > length - 2) return false;
		unsigned bytes = elements[1] + 2;
		if (elements[0] == 48) {
			if (rsn || mode == ANNIBALE_STA_OPEN) return false;
			rsn = elements + 2;
			n = elements[1];
		}
		if (mode == ANNIBALE_STA_OPEN && elements[0] == 221 && bytes >= 6 &&
		    !memcmp(elements + 2, "\x00\x50\xf2\x01", 4)) return false;
		elements += bytes;
		length -= bytes;
	}
	if (mode == ANNIBALE_STA_OPEN) return true;
	if (n < 6 || memcmp(rsn, "\x01\x00\x00\x0f\xac\x04", 6)) return false;
	rsn += 6;
	n -= 6;
	if (!dodge_has_suite(&rsn, &n, 4) ||
	    !dodge_has_suite(&rsn, &n, mode == ANNIBALE_STA_WPA2_EAP ? 1 : 2)) return false;
	/* No protected management frames, fast-transition or SHA256-only AKM. */
	if (!n) return true;
	if (n < 2 || (rsn[0] & 0x40)) return false;
	if (n == 2) return true;
	if (n < 4) return false;
	unsigned ids = rsn[2] | (unsigned)rsn[3] << 8;
	return n == 4 + 16 * ids || n == 8 + 16 * ids;
}

static inline unsigned
dodge_wifi_rsn(int mode, uint8_t *out)
{
	if (mode == ANNIBALE_STA_OPEN) return 0;
	memcpy(out, "\x30\x14\x01\x00\x00\x0f\xac\x04\x01\x00\x00\x0f\xac\x04"
	    "\x01\x00\x00\x0f\xac\x02\x00\x00", 22);
	if (mode == ANNIBALE_STA_WPA2_EAP) out[19] = 1;
	return 22;
}

enum dodge_frame_route { DODGE_DROP, DODGE_IP, DODGE_EAP, DODGE_KEY };

/* A native 802.11 frame replaces the 14-byte Ethernet header with the
 * wireless header and an 8-byte LLC/SNAP header including EtherType. */
static inline unsigned
dodge_wifi_length(unsigned header, unsigned length)
{
	return header + 8 + (length - 14);
}

/* Report only the DHCP stage. Never copy or log an address, transaction
 * identifier, options, network name or packet data. Ignore fragments. */
static inline unsigned
dodge_dhcp_stage(const uint8_t *frame, unsigned length, bool tx)
{
	if (length < 14 + 20 + 8 + 240 || frame[12] != 8 || frame[13] != 0) return 0;
	const uint8_t *ip = frame + 14;
	unsigned header = 4 * (ip[0] & 15);
	unsigned total = (unsigned)ip[2] << 8 | ip[3];
	if (ip[0] >> 4 != 4 || header < 20 || ip[9] != 17 || (ip[6] & 0x3f) || ip[7] ||
	    total > length - 14 || total < header + 8 + 240) return 0;
	const uint8_t *udp = ip + header;
	unsigned n = (unsigned)udp[4] << 8 | udp[5];
	if (udp[0] || udp[2] || udp[1] != (tx ? 68 : 67) || udp[3] != (tx ? 67 : 68) ||
	    n < 248 || n > total - header || udp[8] != (tx ? 1 : 2) ||
	    memcmp(udp + 244, "\x63\x82\x53\x63", 4)) return 0;
	for (unsigned i = 248; i < n;) {
		unsigned tag = udp[i++];
		if (!tag) continue;
		if (tag == 255 || i == n) break;
		unsigned size = udp[i++];
		if (size > n - i) break;
		if (tag == 53 && size == 1 && udp[i] >= 1 && udp[i] <= 8) return udp[i];
		i += size;
	}
	return 0;
}

/* The uncontrolled port is for native 802.1X only. EAPOL-Key is handled
 * by the radio, never by an application. The flags are independent: an
 * associated enterprise station is not yet authorized for IP traffic. */
static inline enum dodge_frame_route
dodge_frame_route(int mode, bool associated, bool authorized, bool tx,
    const uint8_t *frame, unsigned length, const uint8_t *peer, const uint8_t *own)
{
	if (length < 14 || length > 1514 || (!associated && !authorized)) return DODGE_DROP;
	if (frame[12] != 0x88 || frame[13] != 0x8e) return authorized ? DODGE_IP : DODGE_DROP;
	if (mode == ANNIBALE_STA_OPEN || length < 18 || frame[14] < 1 || frame[14] > 3 ||
	    memcmp(frame + 6, tx ? own : peer, 6)) return DODGE_DROP;
	if (memcmp(frame, tx ? peer : own, 6) && memcmp(frame, "\x01\x80\xc2\x00\x00\x03", 6))
		return DODGE_DROP;
	unsigned bytes = (unsigned)frame[16] << 8 | frame[17];
	if (bytes > length - 18) return DODGE_DROP;
	if (frame[15] == 3) return !tx && bytes >= 95 ? DODGE_KEY : DODGE_DROP;
	if (mode != ANNIBALE_STA_WPA2_EAP) return DODGE_DROP;
	if (frame[15] == 0 && bytes >= 4 && ((unsigned)frame[20] << 8 | frame[21]) == bytes)
		return DODGE_EAP;
	if (tx && !bytes && (frame[15] == 1 || frame[15] == 2)) return DODGE_EAP;
	return DODGE_DROP;
}

#endif
