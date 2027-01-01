// SPDX-License-Identifier: GPL-3.0-or-later
// Included only by the standard CPU adapter. One request owns one observed position.
fn buff_scope(q: &Value) -> teach::BuffScope {
    let ids: Vec<String> = arr(&q["effects"]).iter().filter_map(|x| x.as_str().or_else(|| x["id"].as_str()))
        .filter(|x| x.starts_with("aceffect_enemy_")).map(str::to_owned).collect();
    teach::BuffScope::enter((!ids.is_empty()).then(|| (num(&q["round"], 0), ids.into())))
}

fn live_modifiers(g: &mut Game, q: &Value) {
    g.effects = arr(&q["effects"]).iter().filter_map(|x| x.as_object().cloned()).collect();
    g.bounties = arr(&q["bounties"]).iter().filter_map(|x| {
        let left = num(&x["roundsLeft"], 1);
        if left <= 0 || !x["card"].is_object() { return None; }
        Some(aa::game::Bounty {
            id: text(&x["id"]).to_owned(), card: x["card"].clone(), rounds_left: left,
            chooser: x["chooser"].as_str().map(str::to_owned), econ_pick: x["econPick"].as_i64()
        })
    }).collect();
}

fn solo_search(sh: &'static Shared, g: &mut Game, q: &Value, seeds: Option<&[Plan]>) -> Result<Value> {
    let id = g.boss_id.as_deref().ok_or("unknown boss")?;
    if aa::env::sim_ctx().data.raw["game"]["bossRules"]["poolHp"][id].as_f64().is_none() {
        return Err("no boss rules for this encounter".into());
    }
    normal_search(sh, g, q, seeds, 0)
}

fn normal_search(sh: &'static Shared, g: &mut Game, q: &Value, seeds: Option<&[Plan]>, mates: usize) -> Result<Value> {
    let ms = q["ms"].as_u64().unwrap_or(1000).clamp(1, 30000);
    let ask = aa::prepsearch::Ask { ms: Some(ms), mates, team: &[], team_lp: None,
        unite: mates > 0 && flag(&q["unite"]), placed: None };
    let mut cfg = aa::search::Cfg::default();
    if ms <= 1500 { cfg.first = 2; cfg.confirm = 6; cfg.top = 4; cfg.changes = 32; }
    let preference = if g.lp <= 5.0 || g.boss_wave.is_some() { "combat" } else { text(&q["preference"]) };
    aa::prepsearch::normal_seeded(sh, g, &cfg, Some(&Default::default()), &ask, seeds, preference)
        .ok_or_else(|| "no legal search".into())
}

fn proposals(g: &Game, q: &Value) -> Vec<Plan> {
    let mut plans = Vec::new();
    let mut seen = HashSet::new();
    seen.insert(aa::layout::sig(&aa::layout::board_plan(g)));
    for entry in arr(&q["candidates"]) {
        let rows = arr(entry.get("plan").unwrap_or(entry));
        if rows.len() != g.board.v.len() { continue; }
        let mut ids = HashSet::new();
        let plan = rows.iter().map(|v| {
            let uid = u32::try_from(v["uid"].as_u64()?).ok()?;
            if !ids.insert(uid) || !matches!(g.find(uid), Some(Loc::Board(_))) { return None; }
            Some((uid, key(&v["cell"]).ok()?, Dir::parse(&text(&v["dir"]).to_ascii_uppercase())?))
        }).collect::<Option<Plan>>();
        if let Some(plan) = plan {
            if seen.insert(aa::layout::sig(&plan)) && teach::put_plan(&mut g.clone(), &plan) { plans.push(plan); }
        }
    }
    plans
}

impl Engine {
    fn search_candidates(&self, q: &Value, coop: bool) -> Result<Value> {
        let _view = aa::diy::ViewGuard::new();
        let _buffs = buff_scope(q);
        let mut g = self.seat(q)?;
        self.prepare_observation(q, &mut g)?;
        let plans = proposals(&g, q);
        let boss = g.boss_wave.is_some();
        let mut team = Vec::new();
        if boss && g.boss_id.is_none() { return Err("unknown boss".into()); }
        let own = aa::prepjson::state(&g);
        if coop {
            for (j, row) in arr(&q["mates"]).iter().take(3).enumerate() {
                if row.is_null() || num(&row["hp"], 0) <= 0 { team.push(None); continue; }
                let mut mate = self.seat(row)?;
                live_modifiers(&mut mate, row);
                let mut st = aa::prepjson::state(&mate);
                st["level"] = json!(mate.shop.level);
                team.push(Some(aa::prepjson::mate(&own, &st, j + 1)));
            }
        }
        let living = team.iter().flatten().count();
        let (mode, result) = if !boss {
            ("normal", normal_search(self.sh, &mut g, q, Some(&plans), living)?)
        } else if living == 0 {
            if coop && team.is_empty() { return Err("missing teammate observations".into()); }
            ("solo_boss", solo_search(self.sh, &mut g, q, Some(&plans))?)
        } else {
            let ask = aa::prepsearch::Ask { ms: Some(q["ms"].as_u64().unwrap_or(1000).clamp(1,30000)),
                unite: false, mates: living, team: &team, team_lp: q["team_lp"].as_f64(), placed: None };
            ("team_boss", aa::prepsearch::leader_seeded(self.sh, None, &mut g, &Default::default(), &ask, &plans)?)
        };
        Ok(json!({"plan":plan_json(&aa::layout::board_plan(&g)), "search":result, "mode":mode,
            "candidates":plans.len(), "threads":4, "mates":living, "links":g.econ_links,
            "bounties":g.bounties.len(), "effects":arr(&q["effects"]).len(), "enemy_effects":teach::live_buffs().map(|v|v.1.len())}))
    }
}

pub(super) fn simulation(cfg: &super::Profile) -> Result<super::Brain> {
    configure(cfg)?;
    let coop = cfg.coop;
    let (mode, _) = simulation_data(coop);
    std::env::set_var("ECON_PREP_SIM", "1");
    let sh = Box::leak(Box::new(Shared::load_mode(None, mode)));
    let engine = Engine::from_tables(cfg, sh, None, None, false)?;
    let _ = aa::env::sim_ctx();
    Ok(Box::new(move |q| match text(&q["op"]) {
        "status" => Ok(json!({"sim_only":true,"mode":mode,"coop":coop,"threads":4})),
        "search_candidates" => {
            let mut state = q.get("q").unwrap_or(q).clone();
            if let (Some(map), Some(top)) = (state.as_object_mut(), q.as_object()) {
                for (k,v) in top { if k != "q" { map.insert(k.clone(), v.clone()); } }
            }
            std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| engine.search_candidates(&state, coop)))
                .map_err(|_| "invalid simulation input".to_string())?
        }
        _ => Err("sim-only accepts status and search_candidates".into()),
    }))
}
