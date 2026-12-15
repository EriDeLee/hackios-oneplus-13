/* Included in annibale_sta.c. The station thread owns the association.
 * The ioctl thread may deliver one result, but never calls ath12k.
 * Wait on the same event as leave, replacement, power-off and detach. */
static struct {
	bool waiting, ready, lost;
	uint64_t generation;
	uint8_t pmk[32];
} dodge_eap;

/* All callers hold sta_lock. Sample the stop reason before the worker
 * consumes a pending leave/join, without recording any account or frames. */
static const char *
dodge_eap_stop(void)
{
	if (!dodge_eap.waiting) return "inactive";
	if (dodge_eap.lost) return "link-lost";
	if (!sta_ops) return "detached";
	if (!sta_on || (asked_power && !asked_power_on)) return "powered-off";
	if (asked_leave) return "leave";
	if (asked_join) return "replacement";
	return NULL;
}

uint64_t
annibale_sta_eap_generation(void)
{
	lck_mtx_lock(&sta_lock);
	uint64_t generation = dodge_eap_stop() ? 0 : dodge_eap.generation;
	lck_mtx_unlock(&sta_lock);
	return generation;
}

int
annibale_sta_eap_key(uint64_t generation, const uint8_t *msk)
{
	int error = 0;
	lck_mtx_lock(&sta_lock);
	if (dodge_eap_stop() || generation != dodge_eap.generation) {
		error = ENOTCONN;
	} else if (!msk) {
		/* A clear before EAP starts is normal. Do not reuse a pending key. */
		memset_s(dodge_eap.pmk, sizeof(dodge_eap.pmk), 0, sizeof(dodge_eap.pmk));
		dodge_eap.ready = false;
	} else if (dodge_eap.ready) {
		error = EALREADY;
	} else {
		memcpy(dodge_eap.pmk, msk, sizeof(dodge_eap.pmk));
		dodge_eap.ready = true;
	}
	lck_mtx_unlock(&sta_lock);
	if (!error) thread_wakeup((event_t)&sta_ops);
	return error;
}

static int
dodge_eap_associated(const struct annibale_sta_ops *ops)
{
	uint64_t began = mach_absolute_time(), deadline, elapsed;
	uint8_t pmk[32] = { 0 };
	int error = 0;
	clock_interval_to_deadline(90, NSEC_PER_SEC, &deadline);
	lck_mtx_lock(&sta_lock);
	dodge_eap.generation++;
	dodge_eap.waiting = true;
	dodge_eap.ready = false;
	bool active = !dodge_eap_stop() && sta_ops == ops;
	lck_mtx_unlock(&sta_lock);

	if (active) {
		/* wifid starts the native supplicant after association. The
		 * restricted link passes only its EAPOL frames at this point. */
		annibale_apple80211_event(ANNIBALE_STA_JOIN_DONE, 0);
		annibale_apple80211_event(ANNIBALE_STA_LINK, 1);
	}
	lck_mtx_lock(&sta_lock);
	while (active && !dodge_eap_stop() && !dodge_eap.ready && sta_ops == ops) {
		if (mach_absolute_time() >= deadline) {
			error = ETIMEDOUT;
			break;
		}
		/* Keep Settings responsive while iOS is talking to the AP.
		 * No off-channel hardware work here. A named, timed or passive
		 * request stays in order for the station worker after EAP. */
		if (asked_scans_count && heard_count) {
			const struct annibale_sta_scan *scan = &asked_scans[asked_scans_head];
			if (!scan->specific && !scan->ssid_length && !scan->passive && !scan->dwell_ms) {
				asked_scans_head = (asked_scans_head + 1) % ASKED_SCANS_MOST;
				asked_scans_count--;
				lck_mtx_unlock(&sta_lock);
				delay_for_interval(25, NSEC_PER_MSEC);
				annibale_apple80211_event(ANNIBALE_STA_SCAN_DONE, 0);
				lck_mtx_lock(&sta_lock);
				continue;
			}
		}
		(void)lck_mtx_sleep_deadline(&sta_lock, LCK_SLEEP_DEFAULT, (event_t)&sta_ops, THREAD_UNINT, deadline);
	}
	const char *stop = dodge_eap_stop();
	if (!stop && sta_ops != ops) stop = "station-changed";
	if (!stop && !active) stop = "superseded";
	if (stop) {
		error = dodge_eap.lost ? ECONNRESET : ECANCELED;
	}
	if (!error) memcpy(pmk, dodge_eap.pmk, sizeof(pmk));
	memset_s(dodge_eap.pmk, sizeof(dodge_eap.pmk), 0, sizeof(dodge_eap.pmk));
	dodge_eap.waiting = dodge_eap.ready = false;
	lck_mtx_unlock(&sta_lock);
	absolutetime_to_nanoseconds(mach_absolute_time() - began, &elapsed);
	annibale_wifi_tell("dodge: 802.1X wait ended: %s after %llu ms\n",
	    stop ? stop : error ? "timeout" : "native-result", (unsigned long long)(elapsed / 1000000));
	if (!error) error = ops->authorize(pmk);
	memset_s(pmk, sizeof(pmk), 0, sizeof(pmk));
	if (error) {
		ops->leave();
		if (active) annibale_apple80211_event(ANNIBALE_STA_LINK, error);
	} else {
		annibale_apple80211_event(ANNIBALE_STA_RSN_DONE, 0);
	}
	annibale_wifi_tell("dodge: native 802.1X result %d\n", error);
	return error;
}
