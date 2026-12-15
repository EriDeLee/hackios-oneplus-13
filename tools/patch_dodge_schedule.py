"""Compare two legal Mesa IR3 schedules on a narrow set of A830 fragments."""
from pathlib import Path


def patch(ir3: Path, change):
    header = ir3 / "ir3.h"
    shader = ir3 / "ir3_shader.c"
    variant = ir3 / "ir3_shader.h"
    stats = ir3 / "ir3.c"
    post = ir3 / "ir3_postsched.c"
    pre = ir3 / "ir3_sched.c"
    policy = Path(__file__).resolve().parents[1] / "userland/dodge_ir3_schedule.h"
    # Keep the choice local to a variant, above VARIANT_CACHE_START. The
    # two compiles share no scheduler state; IR3 clones the source NIR.
    change(variant, "   bool no_preamble;", """   bool no_preamble;
   bool dodge_reschedule, dodge_ready_loop;
   unsigned dodge_single_stalls;
   unsigned dodge_loop_ops, dodge_loop_nops, dodge_loop_ss, dodge_loop_sy, dodge_loop_mem;""")
    # On the second *loop* compile only, let a ready, pressure-neutral ALU
    # fill an otherwise empty slot. A ready register release still wins.
    # Keep check_instr, should_defer, the fallback pass and post-RA order.
    change(header, "struct ir3 {\n   struct ir3_compiler *compiler;",
           "struct ir3 {\n   struct ir3_compiler *compiler;\n   bool dodge_ready_loop;")
    change(ir3 / "ir3_compiler_nir.c", "   ret = ir3_sched(ir);",
           "   ir->dodge_ready_loop = so->dodge_ready_loop;\n   ret = ir3_sched(ir);")
    change(pre, "   enum choose_instr_dec_rank chosen_rank = DEC_NEUTRAL;",
           """   enum choose_instr_dec_rank chosen_rank = DEC_NEUTRAL;
   bool fill = defer && ctx->block->shader->dodge_ready_loop && ctx->block->loop_depth;
   struct ir3_sched_node *ready_alu = NULL;""")
    anchor = "      /* Prefer higher-ranked instructions, or in the case of a rank tie, the"
    change(pre, anchor, """      if (fill && rank == DEC_NEUTRAL_READY && is_alu(n->instr) &&
          (!ready_alu || ready_alu->max_delay < n->max_delay))
         ready_alu = n;

""" + anchor)
    anchor = '   if (chosen) {\n      di(chosen->instr, "dec%s: chose (%s)", mode, dec_rank_name(chosen_rank));'
    change(pre, anchor, """   if (ready_alu && chosen_rank == DEC_FREED)
      return ready_alu;

""" + anchor)
    # Mesa estimates the latency of every fragment as if it ran with
    # double threadsize. Keep its two existing cost tables intact.
    change(header, """soft_sy_delay(struct ir3_instruction *instr, struct ir3 *shader)
{
   /* TODO: this is just an optimistic guess, we can do better post-RA.
    */
   bool double_wavesize = is_compute_or_frag(shader->type);
""", """dodge_sy_delay(struct ir3_instruction *instr, bool double_wavesize)
{
""")
    anchor = "/* Some instructions don't immediately consume their sources so may introduce a"
    change(header, anchor, """static inline unsigned
soft_sy_delay(struct ir3_instruction *instr, struct ir3 *shader)
{
   return dodge_sy_delay(instr, is_compute_or_frag(shader->type));
}

""" + anchor)
    # Evaluate both binaries with BOTH estimates. This second accumulator
    # is not serialized and does not affect stats used by existing tools.
    change(stats, "   memset(info, 0, sizeof(*info));",
            """   v->dodge_single_stalls = v->dodge_loop_mem = 0;
   v->dodge_loop_ops = v->dodge_loop_nops = v->dodge_loop_ss = v->dodge_loop_sy = 0;
   memset(info, 0, sizeof(*info));""")
    change(stats, "            info->nops_count += nops_count;", """            info->nops_count += nops_count;
            if (block->loop_depth) {
               v->dodge_loop_ops += instrs_count;
               v->dodge_loop_nops += nops_count;
               if (instr->flags & IR3_INSTR_SS) v->dodge_loop_ss += bd->sfu_delay;
               if (instr->flags & IR3_INSTR_SY) {
                  v->dodge_loop_sy += bd->single_delay;
                  v->dodge_loop_mem += bd->mem_delay;
               }
            }""")
    change(stats, "      unsigned mem_delay;", "      unsigned mem_delay, single_delay;")
    change(stats, "         bd->mem_delay = MAX2(bd->mem_delay, pbd->mem_delay);",
           """         bd->mem_delay = MAX2(bd->mem_delay, pbd->mem_delay);
         bd->single_delay = MAX2(bd->single_delay, pbd->single_delay);""")
    change(stats, "               info->systall += bd->mem_delay;",
           """               info->systall += bd->mem_delay;
               v->dodge_single_stalls += bd->single_delay;
               bd->single_delay = 0;""")
    change(stats, "               bd->mem_delay = soft_sy_delay(instr, shader);",
           """               bd->mem_delay = soft_sy_delay(instr, shader);
               bd->single_delay = dodge_sy_delay(instr, false);""")
    change(stats, "               bd->mem_delay -= n;",
           """               bd->mem_delay -= n;
               bd->single_delay -= MIN2(bd->single_delay, 1 + instr->repeat + instr->nop);""")
    # Only soft ranking among DAG heads changes. Keep ir3_required_delay,
    # ir3_required_sync_flags, dependency edges and final legalizer untouched.
    for item in ("instr", "n->instr"):
        normal = f"soft_sy_delay({item}, ctx->block->shader)"
        change(post, normal, f"ctx->v->dodge_reschedule ? dodge_sy_delay({item}, false) : {normal}")
    change(post, "   if (is_ss_producer(instr)) {",
           """   unsigned elapsed = ctx->v->dodge_reschedule ? 1 + instr->repeat + n->delay : 1;
   if (is_ss_producer(instr)) {""")
    for queue in ("ss", "sy"):
        change(post, f"      bd->{queue}_delay--;",
               f"      bd->{queue}_delay -= MIN2(bd->{queue}_delay, elapsed);")
    # Use the pinned K90 spill retry's initialization and ownership path.
    # This is reached only on cache misses, before upload and cache store.
    anchor = "static struct ir3_shader_variant *\ncreate_variant("
    change(shader, anchor, '#include <stdlib.h>\n#include "util/os_time.h"\n' + policy.read_text("utf-8") + r"""

static struct ir3_shader_variant *
dodge_try_schedule(struct ir3_shader *shader, struct ir3_shader_variant *first, void *mem_ctx)
{
   if (!shader->nir) return first;
   bool fresh = !shader->initial_variants_done && !shader->nir->info.internal && !ir3_shader_override_path;
   bool eligible = fresh && dodge_schedule_candidate(first);
   if (!eligible && first->info.instrs_count < 1600) return first;
   const char *profile = getenv("ANNIBALE_PASS_TIMES");
   bool report = profile && profile[0] == '1' && !profile[1];
   static unsigned probes;
   bool loop = !eligible && fresh && dodge_loop_probe(first);
   bool poster = loop && dodge_schedule_safe(first) && getprogname() &&
                 !strcmp(getprogname(), "MercuryPosterExtension");
   if (!eligible && !(loop && (poster || report) && p_atomic_inc_return(&probes) <= 8)) {
      if (report) {
         /* Cache hits never enter this path. Diagnose why a long fragment
          * did not enter the two-schedule comparison during training. */
         static unsigned skipped;
         if (p_atomic_inc_return(&skipped) <= 48)
            printf("dodge: IR3 skip v1 %u %u %u %u %u %u %u %u %u %u %u %u %u\n",
                   first->info.instrs_count, first->info.nops_count, first->info.preamble_instrs_count,
                   (unsigned)shader->initial_variants_done, (unsigned)shader->nir->info.internal,
                   (unsigned)first->has_no_side_effects, (unsigned)first->has_no_ds_effects,
                   (unsigned)first->fs.uses_fbfetch_output, (unsigned)first->fb_read,
                   (unsigned)first->info.loops, (unsigned)first->info.last_baryf,
                   (unsigned)first->info.sy, (unsigned)first->info.systall);
      }
      return first;
   }
   uint64_t began = report ? os_time_get_nano() : 0;
   struct ir3_shader_variant *next = alloc_variant(shader, &first->key, NULL, mem_ctx);
   if (!next) return first;
   next->dodge_reschedule = !loop;
   next->dodge_ready_loop = loop;
   init_variant_inputs(shader, next);
   if (!compile_variant(shader, next)) {
      ralloc_free(next);
      return first;
   }
   bool take = (eligible || poster) && dodge_schedule_better(first, next);
   if (report && loop) {
      printf("dodge: IR3 loop v2 %u %u %u %u %u %u %u %u %u %u %u %u %u %u %llu\n",
             (unsigned)poster, (unsigned)take,
             first->info.instrs_count, first->info.nops_count, next->info.instrs_count, next->info.nops_count,
             first->dodge_loop_ops, first->dodge_loop_nops, first->dodge_loop_ss, first->dodge_loop_sy,
             next->dodge_loop_ops, next->dodge_loop_nops, next->dodge_loop_ss, next->dodge_loop_sy,
             (unsigned long long)((os_time_get_nano() - began) / 1000));
   } else if (report) {
      static unsigned reports;
      if (p_atomic_inc_return(&reports) <= 48)
         printf("dodge: IR3 schedule %u instructions %u/%u nops %u/%u ss %u/%u sy %u/%u single %u/%u cost %llu us\n",
                (unsigned)take, first->info.instrs_count, next->info.instrs_count,
                first->info.nops_count, next->info.nops_count, first->info.sstall, next->info.sstall,
                first->info.systall, next->info.systall, first->dodge_single_stalls, next->dodge_single_stalls,
                (unsigned long long)((os_time_get_nano() - began) / 1000));
   }
   ralloc_free(take ? first : next);
   return take ? next : first;
}

""" + anchor)
    change(shader, """   if (!needs_binning_variant(v) && v->pvtmem_size > 0)
      v = retry_without_preamble(shader, v, mem_ctx);""",
           """   if (!needs_binning_variant(v) && v->pvtmem_size > 0)
      v = retry_without_preamble(shader, v, mem_ctx);
   else if (v->type == MESA_SHADER_FRAGMENT)
      v = dodge_try_schedule(shader, v, mem_ctx);""")
