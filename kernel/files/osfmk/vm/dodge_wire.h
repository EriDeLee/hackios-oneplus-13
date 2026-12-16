/* One successful prepare(), never its earlier failed sizing attempt. */
#ifndef DODGE_WIRE_H
#define DODGE_WIRE_H
struct dodge_paging {
	uint64_t cpu, waited;
	uint32_t calls, before, after, reserved, minimum, target;
};

#ifdef __cplusplus
extern "C" {
#endif
unsigned dodge_wire_enter(struct dodge_paging *);
void dodge_wire_leave(unsigned, struct dodge_paging *);
#ifdef __cplusplus
}
#endif
#endif
