/* The peer can send its first EAPOL-Key before the station thread has
 * installed the result of native EAP. Keep one such frame, not an EAP
 * conversation. Only the supplicant on en0 handles EAP and certificates. */
static void
ethernet_received(struct lx_radio *radio, struct sk_buff *skb)
{
	lx_os_lock();
	enum dodge_frame_route route = dodge_frame_route(radio->security, radio->port_active,
	    radio->joined, false, skb->data, skb->len, radio->target.address, radio->wpa.own);
	if (route == DODGE_KEY) {
		if (!radio->accept_keys) {
			if (skb->len <= sizeof(radio->pending_eapol)) {
				memcpy(radio->pending_eapol, skb->data, skb->len);
				radio->pending_eapol_len = skb->len;
			}
			route = DODGE_DROP;
		} else if (radio->processing_key) {
			route = DODGE_DROP;
		} else {
			radio->processing_key = true;
		}
	}
	if (route != DODGE_DROP) radio->port_users++;
	lx_os_unlock();
	if (route == DODGE_DROP) return;
	if (route == DODGE_KEY) {
		lx_handshake_message(radio, skb->data, skb->len);
	} else {
		if (route == DODGE_IP)
			*(skb->data[0] & 1 ? &radio->received_group : &radio->received) += 1;
		lx_os_net_input(skb->data, skb->len);
	}
	lx_os_lock();
	if (route == DODGE_KEY) radio->processing_key = false;
	radio->port_users--;
	lx_os_unlock();
}
