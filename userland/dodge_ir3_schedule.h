/* An optional second post-RA ordering for long A830 pixel programs.
 * Both orders go through Mesa's normal dependency, synchronization,
 * legalization and assembly passes. The extra estimates are compiler
 * heuristics, not hardware clock measurements. */
#ifndef DODGE_IR3_SCHEDULE_H
#define DODGE_IR3_SCHEDULE_H

/* R122: the three long poster shapes each contain one loop. A whole-
 * program score cannot bound the cost paid on each iteration. This gate
 * permits a diagnostic comparison only, never adoption or cache storage. */
static inline bool
dodge_loop_probe(const struct ir3_shader_variant *v)
{
   const struct ir3_info *i = &v->info;
   return v->type == MESA_SHADER_FRAGMENT && v->compiler->gen == 8 && v->compiler->dev_id &&
          v->compiler->dev_id->chip_id == 0x44050001ull && !v->disasm_info.write_disasm &&
          !v->binning_pass && !v->binning && !v->pvtmem_size && !i->ldp_count && !i->stp_count &&
          i->loops == 1 && i->subgroup_size == 64 && !i->double_threadsize && i->last_baryf &&
          i->instrs_count >= 1600 && i->instrs_count <= 2700 && i->nops_count >= 700 &&
          i->instrs_per_cat[4] >= 60 && i->instrs_per_cat[5] >= 3 && i->instrs_per_cat[5] <= 6;
}

static inline bool
dodge_schedule_candidate(const struct ir3_shader_variant *v)
{
   const struct ir3_compiler *hw = v->compiler;
   const struct ir3_info *i = &v->info;
   return v->type == MESA_SHADER_FRAGMENT && hw->gen == 8 && hw->dev_id &&
          hw->dev_id->chip_id == 0x44050001ull && hw->reg_size_vec4 == 96 &&
          !hw->info->props.supports_double_threadsize && !hw->info->props.has_early_preamble &&
          !hw->info->props.has_fs_tex_prefetch && v->shader_options.real_wavesize == IR3_SINGLE_ONLY &&
          i->subgroup_size == 64 && !i->double_threadsize && !v->binning_pass && !v->binning &&
          !v->disasm_info.write_disasm && !v->no_preamble && !v->early_preamble &&
          !v->num_sampler_prefetch && v->has_no_side_effects && v->has_no_ds_effects &&
          !v->fs.uses_fbfetch_output && !v->fb_read && !v->num_uavs && !v->has_barrier &&
          !v->sample_shading && !v->pvtmem_size && !i->stp_count && !i->ldp_count &&
          !i->loops && i->last_baryf && i->instrs_count >= 384 && i->instrs_count <= 3072 &&
          i->instrs_per_cat[4] >= 8 && i->instrs_per_cat[5] >= 2 && i->instrs_per_cat[5] <= 16 &&
          i->sy && i->sy <= 128 && i->systall >= 32;
}

static inline bool
dodge_schedule_better(const struct ir3_shader_variant *first, const struct ir3_shader_variant *next)
{
   const struct ir3_info *a = &first->info, *b = &next->info;
   if (!next->bin || !next->dodge_reschedule || first->compiler != next->compiler ||
       first->type != next->type || !next->has_no_side_effects || !next->has_no_ds_effects ||
       next->num_uavs || next->has_barrier || next->fs.uses_fbfetch_output || next->fb_read ||
       next->pvtmem_size || b->stp_count || b->ldp_count || next->num_sampler_prefetch ||
       next->early_preamble || next->no_preamble || b->double_threadsize || b->subgroup_size != 64 ||
       next->sample_shading || next->shader_options.real_wavesize != IR3_SINGLE_ONLY ||
       b->max_reg != a->max_reg || b->max_half_reg != a->max_half_reg ||
       b->max_waves != a->max_waves || next->branchstack != first->branchstack ||
       next->constlen != first->constlen || next->inputs_count != first->inputs_count ||
       next->outputs_count != first->outputs_count || next->total_in != first->total_in ||
       memcmp(first->inputs, next->inputs, sizeof(first->inputs)) ||
       memcmp(first->outputs, next->outputs, sizeof(first->outputs)) ||
       next->need_pixlod != first->need_pixlod || next->need_full_quad != first->need_full_quad ||
       b->loops || b->size > a->size || b->sizedwords > a->sizedwords ||
       b->preamble_instrs_count > a->preamble_instrs_count ||
       b->last_baryf > a->last_baryf || b->last_helper > a->last_helper ||
       b->instrs_count > a->instrs_count || b->nops_count > a->nops_count ||
       b->instrs_count - b->nops_count != a->instrs_count - a->nops_count ||
       b->ss > a->ss || b->sy > a->sy || b->sstall > a->sstall || b->systall > a->systall ||
       next->dodge_single_stalls > first->dodge_single_stalls) return false;
   for (unsigned cat = 1; cat < 8; cat++)
      if (b->instrs_per_cat[cat] != a->instrs_per_cat[cat]) return false;
   /* Require improvement with the old latency model too. Do not trade
    * additional real work or padding for a lower predicted wait. */
   return (a->nops_count - b->nops_count) + (a->sstall - b->sstall) +
          (a->systall - b->systall) >= 4;
}

#endif
