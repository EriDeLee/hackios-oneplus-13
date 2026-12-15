#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

/* Only the inputs to the policy. The actual Mesa structures and both
 * schedules are compiled in the pinned arm64e driver build. */
enum { IR3_SINGLE_ONLY = 0, MESA_SHADER_FRAGMENT = 4 };
struct fd_dev_id { uint64_t chip_id; };
struct hw_info {
   struct { bool supports_double_threadsize, has_early_preamble, has_fs_tex_prefetch; } props;
};
struct ir3_compiler {
   unsigned gen, reg_size_vec4;
   struct fd_dev_id *dev_id;
   struct hw_info *info;
};
struct ir3_info {
   uint32_t size;
   uint16_t sizedwords, instrs_count, preamble_instrs_count, nops_count, stp_count, ldp_count;
   int8_t max_reg, max_half_reg, max_waves;
   uint8_t subgroup_size;
   bool double_threadsize;
   uint16_t loops, ss, sy, sstall, systall, last_baryf, last_helper, instrs_per_cat[8];
};
struct ir3_shader_variant {
   struct ir3_compiler *compiler;
   struct ir3_info info;
   unsigned type, branchstack, constlen, inputs_count, outputs_count, total_in;
   unsigned inputs[4], outputs[4];
   unsigned dodge_single_stalls, num_sampler_prefetch, num_uavs, pvtmem_size;
   unsigned dodge_loop_ops, dodge_loop_nops, dodge_loop_ss, dodge_loop_sy, dodge_loop_mem;
   bool binning_pass, no_preamble, early_preamble, has_no_side_effects, has_no_ds_effects;
   bool fb_read, has_barrier, sample_shading, need_pixlod, need_full_quad, dodge_reschedule, dodge_ready_loop;
   struct { unsigned real_wavesize; } shader_options;
   struct { bool write_disasm; } disasm_info;
   struct { bool uses_fbfetch_output; } fs;
   void *binning, *bin;
};

#include "../userland/dodge_ir3_schedule.h"

static struct fd_dev_id gpu = {0x44050001ull};
static struct hw_info hw;
static struct ir3_compiler compiler = {8, 96, &gpu, &hw};
static struct ir3_shader_variant baseline = {
   .compiler = &compiler, .type = MESA_SHADER_FRAGMENT, .bin = &gpu,
   .has_no_side_effects = true, .has_no_ds_effects = true, .dodge_single_stalls = 120,
   .info = {
      .size = 4096, .sizedwords = 1024, .subgroup_size = 64, .max_reg = 5, .max_half_reg = -1,
      .max_waves = 16, .last_baryf = 8, .instrs_count = 540, .nops_count = 105,
      .instrs_per_cat = {110, 52, 230, 100, 40, 8, 0, 0},
      .sstall = 60, .systall = 80, .ss = 16, .sy = 6,
   },
};

int main(void)
{
   if (!dodge_schedule_candidate(&baseline)) return 1;
   struct ir3_shader_variant x = baseline;
   x.info.loops = 1;
   x.info.instrs_count = 2441;
   x.info.nops_count = 1130;
   x.info.instrs_per_cat[4] = 74;
   x.info.instrs_per_cat[5] = 6;
   if (!dodge_loop_probe(&x) || dodge_schedule_candidate(&x)) return __LINE__;
   struct ir3_shader_variant loop = x;
   loop.dodge_loop_ops = 1714;
   loop.dodge_loop_nops = 798;
   loop.dodge_loop_ss = 45;
   loop.dodge_loop_sy = 67;
   loop.dodge_loop_mem = 35;
   struct ir3_shader_variant reordered = loop;
   reordered.dodge_ready_loop = true;
   reordered.info.instrs_count -= 8;
   reordered.info.nops_count -= 8;
   reordered.dodge_loop_ops -= 8;
   reordered.dodge_loop_nops -= 8;
   if (!dodge_schedule_better(&loop, &reordered)) return __LINE__;
#define BAD_LOOP(field, value) do { x = reordered; x.field = value; if (dodge_schedule_better(&loop, &x)) return __LINE__; } while (0)
   BAD_LOOP(dodge_ready_loop, false);
   BAD_LOOP(dodge_reschedule, true);
   BAD_LOOP(has_no_side_effects, false);
   BAD_LOOP(has_no_ds_effects, false);
   BAD_LOOP(dodge_loop_ss, 46);
   BAD_LOOP(dodge_loop_sy, 68);
   BAD_LOOP(dodge_loop_mem, 36);
   BAD_LOOP(dodge_loop_ss, 44); /* one more stall outside the loop */
   BAD_LOOP(dodge_loop_nops, 791);
   BAD_LOOP(dodge_loop_ops, 1705);
   BAD_LOOP(info.max_reg, 6);
   BAD_LOOP(info.loops, 0);
   BAD_LOOP(info.stp_count, 1);
   BAD_LOOP(info.instrs_per_cat[4], 73);
#undef BAD_LOOP
   for (int in = -16; in < 16; in++) {
      for (int out = -16; out < 16; out++) {
         x = loop;
         x.dodge_ready_loop = true;
         x.info.instrs_count += in + out;
         x.info.nops_count += in + out;
         x.dodge_loop_ops += in;
         x.dodge_loop_nops += in;
         if (dodge_schedule_better(&loop, &x) != (in <= -8 && out <= 0)) return __LINE__;
      }
   }
   x = loop;
   x.info.loops = 2;
   if (dodge_loop_probe(&x)) return __LINE__;
   x.info.loops = 1;
   x.info.stp_count = 1;
   if (dodge_loop_probe(&x)) return __LINE__;
#define VETO(field, value) do { x = baseline; x.field = value; if (dodge_schedule_candidate(&x)) return __LINE__; } while (0)
   VETO(type, 0);
   VETO(info.subgroup_size, 128);
   VETO(info.loops, 1);
   VETO(info.instrs_per_cat[5], 17);
   VETO(info.instrs_per_cat[4], 7);
   VETO(info.systall, 31);
   VETO(fs.uses_fbfetch_output, true);
   VETO(fb_read, true);
   VETO(has_no_ds_effects, false);
   VETO(has_no_side_effects, false);
   VETO(pvtmem_size, 128);
   VETO(no_preamble, true);
   VETO(has_barrier, true);
   VETO(num_uavs, 1);
   VETO(num_sampler_prefetch, 1);
   VETO(binning, &gpu);
   VETO(disasm_info.write_disasm, true);
#undef VETO
   gpu.chip_id++;
   if (dodge_schedule_candidate(&baseline)) return 2;
   gpu.chip_id--;
   hw.props.supports_double_threadsize = true;
   if (dodge_schedule_candidate(&baseline)) return 3;
   hw.props.supports_double_threadsize = false;
   struct ir3_shader_variant better = baseline;
   better.dodge_reschedule = true;
   better.info.systall -= 4;
   if (!dodge_schedule_better(&baseline, &better)) return 4;
#define REJECT(field, value) do { x = better; x.field = value; if (dodge_schedule_better(&baseline, &x)) return __LINE__; } while (0)
   REJECT(bin, NULL);
   REJECT(dodge_single_stalls, 121);
   REJECT(info.systall, 77);
   REJECT(info.max_reg, 6);
   REJECT(info.max_waves, 12);
   REJECT(info.ldp_count, 1);
   REJECT(info.instrs_per_cat[5], 7);
   REJECT(info.nops_count, 104);
   REJECT(info.sstall, 61);
   REJECT(info.sy, 7);
   REJECT(info.last_helper, 1);
   REJECT(info.size, 4224);
   REJECT(info.preamble_instrs_count, 1);
   REJECT(inputs[2], 17);
   REJECT(outputs[0], 2);
   REJECT(need_pixlod, true);
#undef REJECT
   for (unsigned bits = 0; bits < 65536; bits++) {
      x = better;
      int n = ((bits >> 8) & 15) - 8;
      int s = ((bits >> 4) & 15) - 8;
      int y = (bits & 15) - 8;
      int u = (bits >> 12) - 8;
      x.info.nops_count += n;
      x.info.instrs_count += n;
      x.info.sstall += s;
      x.info.systall = baseline.info.systall + y;
      x.dodge_single_stalls += u;
      bool take = dodge_schedule_better(&baseline, &x);
      if (take && (n > 0 || s > 0 || y > 0 || u > 0 || n + s + y > -4)) return 5;
      if (!take && n < -3 && s <= 0 && y <= 0 && u <= 0) return 6;
   }
   puts("A830 scheduler: 1024 split loop and 65536 paired cost checks passed");
   return 0;
}
