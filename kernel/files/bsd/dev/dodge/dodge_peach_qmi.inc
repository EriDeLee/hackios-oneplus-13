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
