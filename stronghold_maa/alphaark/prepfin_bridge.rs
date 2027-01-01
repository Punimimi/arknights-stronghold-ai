// SPDX-License-Identifier: GPL-3.0-or-later
// Included by the unified standard adapter only. Every request starts from a
// fresh observation. The generator and the economic network live for one worker.
use aa::prepfin;

struct Preparation {
    generation: teach::GenCfg,
    coop: bool,
}

fn load_standard(
    cfg: &super::Profile, econ: &str, placement: &str,
) -> Result<(Shared, &'static GenRs, Option<Preparation>)> {
    if cfg.placement_mode != "prepfin" {
        // The unified worker opens exactly one profile in its lifetime.
        let generator = Box::leak(Box::new(GenRs::load(placement)?));
        return Ok((Shared::load(Some(econ)), generator, None));
    }
    let (mode, table) = simulation_data(cfg.coop);
    prepfin::setup(econ, placement, placement, table);
    let sh = Shared::load_mode(Some(econ), mode);
    let net = sh.attn.as_ref().ok_or("missing network")?;
    if !net.has_swap() || !net.has_lay() {
        return Err("0.4.0 requires swap and layer-plan inputs".into());
    }
    let missing = prepfin::missing(net.has_swap(), net.has_lay());
    if !missing.is_empty() { return Err(missing.join(", ")); }
    let generation = teach::GenCfg::from_env().ok_or("missing placement model")?;
    Ok((sh, aa::gen::rs().ok_or("missing generator")?, Some(Preparation { generation, coop: cfg.coop })))
}

fn simulation_data(coop: bool) -> (&'static str, &'static str) {
    let (mode, table, buffs) = if coop {
        ("mode_multi_abyss", "layer-table-coop-v0.4.0.json", "enemy_buffs_multi_abyss.json")
    } else {
        ("mode_single_20", "layer-table-solo-v0.4.0.json", "enemy_buffs_single20.json")
    };
    for (k, v) in [
        ("ECON_MODE", mode), ("ECON_LINEUP14", "1"), ("ECON_REAL", "1"),
        ("SH_SIMDATA", "simdata_v3_1_1_diy_p1.json"), ("SH_LOADOUT", "loadout_v3_1_1.json"),
        ("SH_ENEMY_BUFFS", buffs), ("SH_BOSSRULES", "bossrules_mode_multi_abyss.json"),
        ("ECON_DIY_POOL", "diy_pool.json"),
    ] {
        std::env::set_var(k, v);
    }
    (mode, table)
}

fn prep_stats(q: &Value) -> St {
    St {
        refreshes: num(&q["refreshes"], 0),
        buys: num(&q["buys"], 0),
        sells: num(&q["sells"], 0),
        steps: num(&q["steps"], 0),
    }
}

fn observed_wave(g: &mut Game, q: &Value) {
    let round = g.round;
    if g.boss_wave.is_some() {
        // The workbench controls just this player's half of the board.
        g.boss_wave = Some(aa::waves::build_boss_wave(
            g.d, &g.setup, round, g.boss_id.as_deref().unwrap_or(""), true,
        ));
        return;
    }
    let known = |key: &str| q[key].as_str()
        .filter(|s| aa::waves::enemy(g.d, s).is_some()).map(str::to_owned);
    if let Some(id) = known("wave_enemy_key") {
        g.setup.picks.resize(round as usize + 1, None);
        g.setup.picks[round as usize] = Some(aa::waves::Pick {
            round, ty: String::new(), fly: aa::waves::is_fly_key(g.d, &id), key: id,
            normal: known("wave_normal"), elite: known("wave_elite"), first_half: round <= 7,
        });
    }
    g.wave = Some(aa::waves::build_normal_wave(g.d, &g.setup, round));
}

fn observed_pool(g: &mut Game, q: &Value) {
    // No inference from unobserved opponents or hypothetical shop rolls.
    for row in arr(&q["pool"]) {
        if let Some(e) = row[0].as_str().and_then(|id| g.d.cid(id))
            .and_then(|id| g.pool.entries.get_mut(id as usize)).and_then(Option::as_mut)
        {
            if let Some(left) = row[1].as_i64().filter(|v| (0..=e.cap).contains(v)) {
                e.left = left;
            }
        }
    }
}

impl Engine {
    fn prepare_observation(&self, q: &Value, g: &mut Game) -> Result<()> {
        if self.gen.is_none_or(|gen| gen.has_ways()) { observed_wave(g, q); }
        live_modifiers(g, q);
        let Some(prep) = &self.prep else { return Ok(()) };
        aa::econ::team::set(None);
        observed_pool(g, q);
        let mates = arr(&q["mates"]);
        if prep.coop && !mates.is_empty() {
            // Same snap/assemble mapping as upstream. Never carry a stale team
            // across rounds or project a guessed teammate into the live board.
            let mut seats = vec![aa::econ::team::snap(g, &self.sh.tabs)];
            for mate in mates.iter().take(3) {
                // A null teammate denotes an eliminated seat, never a default 30 HP player.
                if mate.is_null() { continue; }
                let other = self.seat(mate)?;
                seats.push(aa::econ::team::snap(&other, &self.sh.tabs));
            }
            aa::econ::team::set(Some(std::sync::Arc::new(aa::econ::team::assemble(&seats, 0))));
        }
        Ok(())
    }

    // This is step 1 of prepfin. Dragging a piece out and its replacement
    // in requires two independent game receipts. Do not simulate either
    // receipt into the final layout returned to the player.
    fn prep_swaps(&self, q: &Value, g: &mut Game) -> Result<Value> {
        if self.prep.is_none() { return Err("profile does not use swaps".into()); }
        let sh = &self.sh;
        let st = prep_stats(q);
        let mut logits = prepfin::forward(sh.attn.as_ref().ok_or("missing economy network")?);
        let mut changes = Vec::new();
        let score = |g: &Game| g.score_lineup(&sh.tabs, &sh.score,
            g.wave.as_ref().map_or(0.0, |w| w.enemies()));
        prepfin::swaps(g, &score, |g, s, cands, ly| {
            let ctx = g.cctx(&sh.tabs);
            let tk = aa::econ::tokens::Toks {
                ly, ..g.tokens(&sh.tabs, &ctx, &st, "econ", Some((s.total, s.dmg, s.surv, s.pen)), cands)
            };
            let a = aa::econ::policy::sample(&logits(&tk, cands), &mut || 0.0, true).0;
            if let Act::Swap(i, o) = cands[a].act { changes.push((i, o)); }
            a
        });
        Ok(json!({"swaps":changes}))
    }

    fn prep_layout(&self, q: &Value, g: &mut Game, prep: &Preparation) -> Result<Value> {
        let sh = &self.sh;
        let t = prepfin::Tables { tabs: &sh.tabs, gains: &sh.gains, score: &sh.score };
        let obs = prepfin::Prep { st: prep_stats(q), score: None };
        let opts = prepfin::Opts { summons: false, overflow: false, trial: Some(q["trial"].as_bool() == Some(true)) };
        let mut logits = prepfin::forward(sh.attn.as_ref().ok_or("missing economy network")?);
        let mut net = prepfin::Net { swap: false, lay: true, logits: &mut logits };
        let result = prepfin::finish(g, &t, &prep.generation, &obs, opts, &mut net)?;
        let search = if q["search"].as_bool() == Some(true) {
            let mut ask = json!({"search":true, "unite":q["unite"],
                "teamLp":q.get("team_lp").unwrap_or(&q["teamLp"])});
            if let Some(ms) = q["ms"].as_u64() { ask["ms"] = json!(ms.min(30_000)); }
            if prep.coop && g.wave.is_none() {
                // Convert the adapter's seat rows before upstream assigns distinct teammate UIDs.
                let mut team = Vec::new();
                for row in arr(&q["mates"]).iter().take(3) {
                    if row.is_null() { team.push(Value::Null); continue; }
                    let mate = self.seat(row)?;
                    let mut state = aa::prepjson::state(&mate);
                    state["level"] = json!(mate.shop.level);
                    team.push(state);
                }
                ask["mates"] = json!(team);
            }
            if g.boss_wave.is_some() && !prep.coop {
                solo_search(self.sh, g, &ask, None).unwrap_or_else(|error| json!({"error":error}))
            } else {
                aa::prepjson::search(self.sh, &prep.generation, g, &ask, &result.placed)
            }
        } else { Value::Null };
        // Return only the final board, including any successful trial and search.
        let plan = aa::layout::board_plan(g);
        Ok(json!({"plan":plan_json(&plan), "source":"prepfin", "links":g.econ_links,
                  "trial":result.lc.get("tr"), "search":search, "layer_plan":result.lc, "scored":0}))
    }

    fn prep_field(&self, g: &mut Game, uid: u32) -> Result<Value> {
        // Give a single new operator a legal free tile. End-of-prep swaps
        // and full-board moves are never emitted for this incremental call.
        if !matches!(g.find(uid), Some(Loc::Hand(_))) || !g.apply_cand(&Act::Field(uid)) {
            return Err("cannot field that unit".into());
        }
        let Some(Loc::Board(pos)) = g.find(uid) else { return Err("no free tile".into()) };
        let dir = g.piece(uid).and_then(|p| p.dir).unwrap_or(Dir::Right);
        Ok(json!({"plan":plan_json(&vec![(uid,pos,dir)]),"source":"field","scored":0,"incremental":true}))
    }
}
