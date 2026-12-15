/* PJZ110 5D0D, OxygenOS .402. PMIH010X SID 7, HAP530_HV only.
 * Register definitions and sequencing: OnePlusOSS/android_kernel_oneplus_sm8750
 * 0c0b76fbb2448cfd89ca878fbb22c08e183194ba, drivers/input/misc/qcom-hv-haptics.c.
 * A transaction owns only the haptics config and pattern registers listed
 * below. No boost writes, SDAM/PBS commands, or calibration from another phone.
 */
#ifndef DODGE_HAPTIC_H
#define DODGE_HAPTIC_H

enum {
	DH_PERIOD_US = 7692, DH_PERIOD_STEPS = DH_PERIOD_US / 5,
	DH_DRIVE_US = DH_PERIOD_STEPS * 5, DH_VMAX_MV = 2400,
	DH_DIRECT = 1, DH_PLAY = 0x80, DH_READY = 3,
	DH_CYCLES = 6, DH_LIMIT = 128, DH_RING = 8,
	DH_SILENCE = 256, DH_RATE = 48000
};

struct dh_identity {
	uint8_t driver, pattern, boost, hw, enabled, play, power, fault, follow, regulator;
};

struct dh_change {
	uint16_t reg;
	uint8_t len, old[2];
};

struct dh_device {
	struct dh_change undo[16];
	unsigned count;
	unsigned stop_polls;
	uint8_t stop_power, stop_fault, original_en, original_play;
	bool playing, stop_ack, emergency;
};

/* Transport functions are supplied by the driver, or by the host test. */
static bool dh_read(uint16_t reg, uint8_t *data, unsigned len);
static bool dh_write(uint16_t reg, const uint8_t *data, unsigned len);
static void dh_delay(unsigned us);

static bool
dh_identify(struct dh_identity *id)
{
	return dh_read(0xf001, &id->driver, 1) && dh_read(0xf101, &id->pattern, 1) &&
	    dh_read(0xf201, &id->boost, 1) && dh_read(0xf00d, &id->hw, 1) &&
	    dh_read(0xf046, &id->enabled, 1) && dh_read(0xf04c, &id->play, 1) &&
	    dh_read(0xf00b, &id->power, 1) && dh_read(0xf00c, &id->fault, 1) &&
	    dh_read(0xf241, &id->follow, 1) && dh_read(0xf246, &id->regulator, 1);
}

static bool
dh_idle(const struct dh_identity *id)
{
	return id->driver == 5 && id->pattern == 5 && id->boost != 0xff &&
	    id->hw != 0xff && (id->hw & 2) && !(id->play & DH_PLAY) &&
	    !(id->power & 3) && !id->fault && !(id->enabled & 0x7f) &&
	    (!(id->regulator & 0x80) || (id->follow & 0x80));
}

static bool
dh_put(uint16_t reg, const uint8_t *data, unsigned len)
{
	uint8_t readback[2];
	return (len == 1 || len == 2) && dh_write(reg, data, len) &&
	    dh_read(reg, readback, len) && !memcmp(data, readback, len);
}

/* Journal before issuing a write. A lost completion is not proof that
 * nothing was changed. Record each register only once, even across updates. */
static bool
dh_update(struct dh_device *dev, uint16_t reg, uint8_t mask, uint8_t value)
{
	unsigned len = reg == 0xf05c ? 2 : 1;
	uint8_t before[2] = {0}, next[2] = {0};
	if (!dh_read(reg, before, len)) return false;
	if (reg == 0xf04c && (before[0] & DH_PLAY)) return false;
	next[0] = (before[0] & ~mask) | (value & mask);
	if (len == 2) next[1] = (uint8_t)(DH_PERIOD_STEPS & 255);
	bool unchanged = !memcmp(before, next, len);
	/* Emergency stop can zero EN and amplitude even if the setup found
	 * them already at their targets (R140 entered with EN=0x80). */
	if (unchanged && reg != 0xf046 && reg != 0xf126) return true;
	unsigned i = 0;
	while (i < dev->count && dev->undo[i].reg != reg) i++;
	if (i == dev->count) {
		if (i >= sizeof(dev->undo) / sizeof(dev->undo[0])) return false;
		dev->undo[i] = (struct dh_change){ reg, (uint8_t)len, { before[0], before[1] } };
		dev->count++;
	}
	/* A failed read cannot have started the motor. Once journaled,
	 * even an unacknowledged PLAY must be explicitly stopped. */
	if (reg == 0xf04c) dev->playing = true;
	return unchanged || dh_put(reg, next, len);
}

static bool
dh_fault_free(void)
{
	uint8_t fault;
	return dh_read(0xf00c, &fault, 1) && !fault;
}

static bool
dh_power(struct dh_device *dev, unsigned target)
{
	/* .402 haptics_wait_brake_complete: no brake samples, one cycle of
	 * margin, checking every half-cycle through the last poll. The original
	 * 8 x 500 us was shorter than one 130 Hz cycle. Keep READY independent. */
	unsigned limit = target ? 8 : 3;
	for (unsigned i = 0; i < limit; ++i) {
		uint8_t power = 0xff, fault = 0xff;
		dh_delay(target ? 500 : DH_PERIOD_US / 2);
		bool read_ok = dh_read(0xf00b, &power, 1) && dh_read(0xf00c, &fault, 1);
		if (!target) {
			dev->stop_polls = i + 1;
			dev->stop_power = power;
			dev->stop_fault = fault;
		}
		if (!read_ok || power == 0xff || fault) return false;
		if ((power & 3) == target) return true;
	}
	return false;
}

static bool
dh_begin(struct dh_device *dev, uint8_t amp)
{
	struct dh_identity id;
	uint8_t cl, zx;
	if (!amp || amp > DH_LIMIT || dev->count || dev->playing ||
	    !dh_identify(&id) || !dh_idle(&id)) return false;
	dev->emergency = dev->stop_ack = false;
	dev->stop_polls = 0;
	dev->stop_fault = dev->stop_power = 0xff;
	dev->original_en = id.enabled;
	dev->original_play = id.play;
	/* HAP530 uses hardware-follow boost. Avoid an inherited open-loop
	 * charge path. Keep the vendor's 500 us enable debounce and 500 mV
	 * headroom at this voltage, regardless of nominal coil impedance. */
	if (!dh_update(dev, 0xf04b, 0x10, 0x10)) return false;
	dh_delay(500);
	if (!dh_update(dev, 0xf046, 0x80, 0x80) ||
	    !dh_update(dev, 0xf067, 0x7f, 500 / 50) ||
	    !dh_read(0xf06f, &zx, 1) || !dh_read(0xf14a, &cl, 1) ||
	    !dh_update(dev, 0xf06f, 0x04, 0x04) ||
	    !dh_update(dev, 0xf14a, 0x80, 0) ||
	    !dh_fault_free() || !dh_update(dev, 0xf048, 0xff, DH_VMAX_MV / 50) ||
	    !dh_update(dev, 0xf06f, 0x04, zx) || !dh_update(dev, 0xf14a, 0x80, cl) ||
	    !dh_update(dev, 0xf049, 0x13, 1) ||
	    !dh_update(dev, 0xf072, 0x0c, 4) ||
	    !dh_update(dev, 0xf05c, 0x0f, DH_PERIOD_STEPS >> 8) ||
	    !dh_update(dev, 0xf063, 0x80, 0) ||
	    !dh_update(dev, 0xf126, 0xff, amp) ||
	    !dh_fault_free()) return false;
	/* All fifteen .402 short effects disable the brake and auto resonance. */
	return dh_update(dev, 0xf04c, 0xff, DH_PLAY | DH_DIRECT) && dh_power(dev, DH_READY);
}

static bool
dh_amplitude(struct dh_device *dev, uint8_t amp)
{
	return dev->playing && amp && amp <= DH_LIMIT && dh_fault_free() &&
	    dh_update(dev, 0xf126, 0xff, amp);
}

/* Stop before restoring the previous configuration. In particular, never
 * restore an old nonzero amplitude or a higher VMAX while PLAY is uncertain. */
static bool
dh_release(struct dh_device *dev)
{
	bool ok = true;
	if (dev->playing) {
		uint8_t stop = DH_DIRECT, zero = 0;
		dev->stop_ack = dh_put(0xf04c, &stop, 1);
		if (!dev->stop_ack || !dh_power(dev, 0)) {
			dev->emergency = true;
			(void)dh_put(0xf126, &zero, 1);
			(void)dh_put(0xf04c, &stop, 1);
			(void)dh_put(0xf046, &zero, 1);
			return false;
		}
		dh_delay(500);
		dev->playing = false;
	}
	unsigned pending = 0;
	for (unsigned i = dev->count; i; --i) {
		struct dh_change *v = &dev->undo[i-1];
		if (v->reg == 0xf046 && (v->old[0] & 128)) {
			uint8_t en;
			if (dh_read(0xf046, &en, 1) && en == v->old[0]) continue;
			if (!dh_fault_free()) {
				pending |= 1u << (i-1);
				ok = false;
				continue;
			}
			dh_delay(500);
		}
		if (!dh_put(v->reg, v->old, v->len)) {
			pending |= 1u << (i-1);
			ok = false;
		}
	}
	unsigned retained = 0;
	for (unsigned i = 0; i < dev->count; i++)
		if (pending & (1u << i)) dev->undo[retained++] = dev->undo[i];
	dev->count = retained;
	return ok;
}

/* Carry fractional samples across writes. One 7690 us hardware period
 * contains 369.12 mono samples, not a whole number of 256-frame writes. */
struct dh_pcm {
	uint32_t fraction, peak, periods, dropped;
	uint8_t ring[DH_RING], head, used;
};

/* A PCM callback, including a silent one, is not an actuator request.
 * Keep only aggregate timing and counts, never the samples themselves. */
struct dh_voice {
	uint64_t first, last;
	unsigned active, accepted, unpowered, resting;
};

static void
dh_note_voice(struct dh_voice *log, unsigned *used, unsigned capacity, uint64_t now,
    bool power, bool rest)
{
	if (!capacity || *used > capacity) return;
	if (!*used || now < log[*used - 1].last || now - log[*used - 1].last > 32000) {
		if (*used == capacity) return;
		log[(*used)++] = (struct dh_voice){ .first = now };
	}
	struct dh_voice *v = &log[*used - 1];
	v->last = now;
	v->active++;
	if (!power) v->unpowered++;
	else if (rest) v->resting++;
	else v->accepted++;
}

static void
dh_emit(struct dh_pcm *s)
{
	uint32_t amp = (s->peak * DH_LIMIT + 16384) >> 15;
	if (s->peak <= DH_SILENCE) amp = 0;
	s->peak = 0;
	if (!amp && !s->used) return;
	if (s->used == DH_RING) {
		s->dropped++;
		return;
	}
	s->ring[(s->head + s->used++) % DH_RING] = (uint8_t)amp;
	s->periods++;
}

static void
dh_pcm_push(struct dh_pcm *s, const int16_t *samples, unsigned count)
{
	for (unsigned i = 0; i < count; ++i) {
		int value = samples[i];
		unsigned magnitude = value < 0 ? (unsigned)-value : (unsigned)value;
		if (!s->fraction && magnitude <= DH_SILENCE) continue;
		if (magnitude > s->peak) s->peak = magnitude;
		s->fraction += 1000000;
		if (s->fraction >= DH_DRIVE_US * DH_RATE) {
			s->fraction -= DH_DRIVE_US * DH_RATE;
			if (s->peak <= DH_SILENCE) s->fraction = 0;
			dh_emit(s);
		}
	}
}

static uint8_t
dh_take(struct dh_pcm *s)
{
	if (!s->used) return 0;
	uint8_t amp = s->ring[s->head];
	s->head = (s->head + 1) % DH_RING;
	s->used--;
	return amp;
}

#endif
