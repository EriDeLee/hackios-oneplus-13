/* .402 5D0D: regulator-ocp-notifier periph-%03x-supply phandles.
 * These supplies are shared with the display and USB PHY. Never send an
 * RPMh request for an already live rail. Only accept a stable, in-range
 * hardware readback or a verified idle state before requesting power. */
struct dc_phy_rail {
	const char *name;
	unsigned ppid, vrm, min_mv, max_mv;
};

static const struct dc_phy_rail dc_phy_rails[] = {
	{"ldog3", 0x6c3, 0x44000, 1200, 1256},
	{"ldof1", 0x5c1, 0x43000,  880,  920},
};

struct dc_phy_state {
	uint8_t type, status, enable, low, high, mode;
};

enum dc_phy_condition { DC_PHY_UNKNOWN, DC_PHY_IDLE, DC_PHY_POWERED };

static enum dc_phy_condition
dc_phy_check(const struct dc_phy_rail *rail, const struct dc_phy_state *s)
{
	if (s->type != 4 || s->status == 0xff || s->enable == 0xff || s->mode == 0xff)
		return DC_PHY_UNKNOWN;
	if (!((s->status | s->enable) & 128)) return DC_PHY_IDLE;
	unsigned mv = s->low | (unsigned)s->high << 8;
	return (s->status & s->enable & 128) && (s->mode & 7) == 7 &&
	    mv >= rail->min_mv && mv <= rail->max_mv ? DC_PHY_POWERED : DC_PHY_UNKNOWN;
}
