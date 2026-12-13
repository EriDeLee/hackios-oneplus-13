/* Included in ath12k qmi.c after its AUX response descriptor. Peach WLFW
 * requests the TME-Lite file between target capabilities and REGDB. Keep
 * the allocation for the lifetime of this single, RAM-booted PCIe device. */
static noinline_for_stack int
dodge_peach_tme(struct ath12k_base *ab)
{
	struct dodge_tme_request {
		u32 type;
		u64 address;
		u32 size;
	};
	static const struct qmi_elem_info layout[] = {
		{ .data_type = QMI_SIGNED_4_BYTE_ENUM, .elem_len = 1, .elem_size = 4,
		  .array_type = NO_ARRAY, .tlv_type = 1, .offset = offsetof(struct dodge_tme_request, type) },
		{ .data_type = QMI_UNSIGNED_8_BYTE, .elem_len = 1, .elem_size = 8,
		  .array_type = NO_ARRAY, .tlv_type = 2, .offset = offsetof(struct dodge_tme_request, address) },
		{ .data_type = QMI_UNSIGNED_4_BYTE, .elem_len = 1, .elem_size = 4,
		  .array_type = NO_ARRAY, .tlv_type = 3, .offset = offsetof(struct dodge_tme_request, size) },
		{ .data_type = QMI_EOTI, .array_type = NO_ARRAY, .tlv_type = QMI_COMMON_TLV_TYPE },
	};
	static struct m3_mem_region patch;
	struct qmi_wlanfw_aux_uc_info_resp_msg_v01 reply = {};
	struct dodge_tme_request req = {};
	struct qmi_txn txn;
	int error;
	if (!patch.vaddr) {
		const struct firmware *fw = ath12k_core_firmware_request(ab, "tmel_peach_20.elf");
		if (IS_ERR(fw)) return PTR_ERR(fw);
		if (fw->size != 55204 || memcmp(fw->data, "\177ELF", 4)) {
			release_firmware(fw);
			return -EINVAL;
		}
		patch.vaddr = dma_alloc_coherent(ab->dev, fw->size, &patch.paddr, GFP_KERNEL);
		if (patch.vaddr) {
			memcpy(patch.vaddr, fw->data, fw->size);
			patch.size = fw->size;
		}
		release_firmware(fw);
		if (!patch.vaddr) return -ENOMEM;
	}
	req.address = patch.paddr;
	req.size = patch.size;
	error = qmi_txn_init(&ab->qmi.handle, &txn, qmi_wlanfw_aux_uc_info_resp_msg_v01_ei, &reply);
	if (error < 0) return error;
	error = qmi_send_request(&ab->qmi.handle, NULL, &txn, 0x005b, 25, layout, &req);
	if (error < 0) {
		qmi_txn_cancel(&txn);
		return error;
	}
	error = qmi_txn_wait(&txn, msecs_to_jiffies(ATH12K_QMI_WLANFW_TIMEOUT_MS));
	if (error < 0) return error;
	ath12k_info(ab, "dodge: Peach TME-Lite result %u/%u\n", reply.resp.result, reply.resp.error);
	/* 1/83 is an explicit rejection of an optional request seen on Peach. */
	return !reply.resp.result || (reply.resp.result == 1 && reply.resp.error == 83) ? 0 : -EIO;
}

/* Sun CNSS passes the .402 config after the two microcode buffers.
 * The wire count is u16; total is the number of bytes still to send. */
struct dodge_trace_config {
	u32 total, segment, length;
	u8 data[6144], end;
};

static noinline_for_stack int
dodge_peach_config(struct ath12k_base *ab)
{
	static const struct qmi_elem_info layout[] = {
		{ .data_type = QMI_UNSIGNED_4_BYTE, .elem_len = 1, .elem_size = 4,
		  .array_type = NO_ARRAY, .tlv_type = 0x10, .offset = offsetof(struct dodge_trace_config, total) },
		{ .data_type = QMI_UNSIGNED_4_BYTE, .elem_len = 1, .elem_size = 4,
		  .array_type = NO_ARRAY, .tlv_type = 0x11, .offset = offsetof(struct dodge_trace_config, segment) },
		{ .data_type = QMI_DATA_LEN, .elem_len = 1, .elem_size = 2,
		  .array_type = NO_ARRAY, .tlv_type = 0x12, .offset = offsetof(struct dodge_trace_config, length) },
		{ .data_type = QMI_UNSIGNED_1_BYTE, .elem_len = 6144, .elem_size = 1,
		  .array_type = VAR_LEN_ARRAY, .tlv_type = 0x12, .offset = offsetof(struct dodge_trace_config, data) },
		{ .data_type = QMI_UNSIGNED_1_BYTE, .elem_len = 1, .elem_size = 1,
		  .array_type = NO_ARRAY, .tlv_type = 0x13, .offset = offsetof(struct dodge_trace_config, end) },
		{ .data_type = QMI_EOTI, .array_type = NO_ARRAY, .tlv_type = QMI_COMMON_TLV_TYPE },
	};
	const struct firmware *fw = ath12k_core_firmware_request(ab, "qdss_trace_config_v2.cfg");
	struct dodge_trace_config *req;
	int error = 0;
	if (IS_ERR(fw)) return PTR_ERR(fw);
	if (fw->size != 6241) {
		release_firmware(fw);
		return -EINVAL;
	}
	req = kzalloc(sizeof(*req), GFP_KERNEL);
	if (!req) {
		release_firmware(fw);
		return -ENOMEM;
	}
	for (u32 pos = 0; pos < fw->size; pos += req->length, req->segment++) {
		struct qmi_wlanfw_aux_uc_info_resp_msg_v01 reply = {};
		struct qmi_txn txn;
		req->total = fw->size - pos;
		req->length = req->total < sizeof(req->data) ? req->total : sizeof(req->data);
		req->end = req->length == req->total;
		memcpy(req->data, fw->data + pos, req->length);
		error = qmi_txn_init(&ab->qmi.handle, &txn, qmi_wlanfw_aux_uc_info_resp_msg_v01_ei, &reply);
		if (error < 0) break;
		error = qmi_send_request(&ab->qmi.handle, NULL, &txn, 0x44, 6167, layout, req);
		if (error < 0) {
			qmi_txn_cancel(&txn);
			break;
		}
		error = qmi_txn_wait(&txn, msecs_to_jiffies(ATH12K_QMI_WLANFW_TIMEOUT_MS));
		if (error < 0) break;
		if (reply.resp.result) {
			ath12k_warn(ab, "dodge: Peach config rejected %u/%u\n", reply.resp.result, reply.resp.error);
			error = -EIO;
			break;
		}
		error = 0;
	}
	ath12k_info(ab, "dodge: Peach config %u segments result %d\n", req->segment, error);
	kfree(req);
	release_firmware(fw);
	return error;
}
