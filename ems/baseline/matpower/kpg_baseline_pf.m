function r = kpg_baseline_pf(mpc, w, ref_gen, V0, opt)
%KPG_BASELINE_PF  Baseline AC power flow of KPG 193 with MATPOWER 8.
%   R = KPG_BASELINE_PF(MPC, W, REF_GEN, V0, OPT)
%
%   Same outer loops as the pandapower engine (ems.baseline.network), around
%   MATPOWER's Newton-Raphson solver (newtonpf):
%     * distributed slack: the reference unit's mismatch is shared over the
%       units with weight W > 0 (in proportion to W) until it is below
%       OPT.slack_tol_mw; units pushed past Pmin / Pmax are fixed at the
%       limit and drop out of the distribution
%     * reactive limits per regulated bus: PV -> PQ (every unit at that bus
%       at its limit) and PQ -> PV back-switching when the voltage is on the
%       side where the units would move back inside their limits, at most
%       OPT.max_back times per bus. With a distributed slack the reference
%       bus is limited too; the angle reference then moves to the PV unit
%       with the largest Pmax.
%
%   MPC     MATPOWER case, consecutive bus numbers 1..nb, all hourly data set
%   W       ng x 1 slack weights (0 = not participating)
%   REF_GEN index of the reference unit (1-based)
%   V0      nb x 1 complex start voltages, or [] for a flat start
%   OPT     struct: tol, max_it, max_outer, slack_tol_mw, enforce_q, dist_slack, max_back
%
%   R       struct: success, V, Pg, Qg, qmode (per unit: 0 PV, +1 Qmax, -1 Qmin),
%           ref_gen, losses_mw, n_outer, n_nr_it

define_constants;
baseMVA = mpc.baseMVA; bus = mpc.bus; gen = mpc.gen; branch = mpc.branch;
nb = size(bus, 1); ng = size(gen, 1);
mpopt = mpoption('verbose', 0, 'out.all', 0, 'pf.alg', 'NR', ...
                 'pf.tol', opt.tol, 'pf.nr.max_it', opt.max_it);
[Ybus, Yf, Yt] = makeYbus(baseMVA, bus, branch);

on = gen(:, GEN_STATUS) > 0;
w = w(:) .* on;
gbus = gen(:, GEN_BUS);
qmode = zeros(ng, 1);         % per unit, all units at a bus share it
nback = zeros(nb, 1);
r.success = false; r.n_outer = 0; r.n_nr_it = 0;

if isempty(V0)
  V0 = ones(nb, 1);
end
V = V0;

for outer = 1:opt.max_outer
  r.n_outer = outer;
  % ---- bus types ---------------------------------------------------------
  pvmask = on & qmode == 0;
  refbus = gbus(ref_gen);
  type = PQ * ones(nb, 1);
  type(gbus(pvmask)) = PV;
  type(refbus) = REF;
  ref = find(type == REF); pv = find(type == PV); pq = find(type == PQ);
  bus(:, BUS_TYPE) = type;
  % voltage magnitude at regulated buses = set-point of their units
  Vm = abs(V); Va = angle(V);
  Vm(gbus(pvmask)) = gen(pvmask, VG);
  V = Vm .* exp(1j * Va);
  % ---- Newton-Raphson ------------------------------------------------------
  Sbus = @(Vm) makeSbus(baseMVA, bus, gen, mpopt, Vm);
  [V, success, it] = newtonpf(Ybus, Sbus, V, ref, pv, pq, mpopt);
  r.n_nr_it = r.n_nr_it + it;
  if ~success
    return;
  end
  gen_set = gen;
  [bus_s, gen_s, branch_s] = pfsoln(baseMVA, bus, gen, branch, Ybus, Yf, Yt, V, ref, pv, pq, mpopt);
  changed = false;

  % ---- distributed slack and P limits --------------------------------------------
  if opt.dist_slack
    % pfsoln puts the reference bus mismatch on the first unit at that bus,
    % which need not be REF_GEN: take the bus total
    atref = on & gbus == gbus(ref_gen);
    dP = sum(gen_s(atref, PG)) - sum(gen_set(atref, PG));
    if abs(dP) > opt.slack_tol_mw && any(w > 0)
      P = gen_set(:, PG) + dP * w / sum(w);
      hi = w > 0 & P > gen(:, PMAX) + 1e-3;
      lo = w > 0 & P < gen(:, PMIN) - 1e-3;
      fix = hi | lo;
      if any(fix) && ~any(w(~fix) > 0)
        % every participating unit would leave its limits: keep the
        % reference unit absorbing the rest (reported as outside limits)
        P(fix) = gen_set(fix, PG);
        P(ref_gen) = gen_set(ref_gen, PG) + dP;
        gen(:, PG) = P; w(:) = 0;
      else
        P(hi) = gen(hi, PMAX); P(lo) = gen(lo, PMIN);
        w(fix) = 0;
        gen(:, PG) = P;
      end
      changed = true;
    end
  end

  % ---- reactive limits per regulated bus ----------------------------------
  if opt.enforce_q
    regb = unique(gbus(on))';
    for b = regb
      g = find(on & gbus == b);
      mode = qmode(g(1));
      if b == gbus(ref_gen) && ~opt.dist_slack
        continue;
      end
      if mode == 0
        q = sum(gen_s(g, QG));
        qmax = sum(gen(g, QMAX)); qmin = sum(gen(g, QMIN));
        new = (q > qmax + 1e-4) - (q < qmin - 1e-4);
        if new ~= 0
          if b == gbus(ref_gen)
            cand = find(on & qmode == 0 & gbus ~= b & w > 0);
            if isempty(cand), cand = find(on & qmode == 0 & gbus ~= b); end
            if isempty(cand), continue; end
            [~, k] = max(gen(cand, PMAX));
            ref_gen = cand(k);
          end
          qmode(g) = new;
          if new > 0, gen(g, QG) = gen(g, QMAX); else, gen(g, QG) = gen(g, QMIN); end
          changed = true;
        end
      else
        v = abs(V(b)); vset = gen(g(1), VG);
        back = (mode == 1 && v > vset + 1e-6) || (mode == -1 && v < vset - 1e-6);
        if back && nback(b) < opt.max_back
          qmode(g) = 0; nback(b) = nback(b) + 1;
          changed = true;
        end
      end
    end
  end

  if ~changed
    r.success = true;
    r.V = V;
    % active power: set-points, plus the remaining reference-bus mismatch
    % (below slack_tol_mw, or all of it when the slack could not be
    % distributed) on the reference unit
    atref = on & gbus == gbus(ref_gen);
    r.Pg = gen(:, PG);
    r.Pg(ref_gen) = r.Pg(ref_gen) + sum(gen_s(atref, PG)) - sum(gen(atref, PG));
    r.Qg = gen_s(:, QG);
    lim = qmode ~= 0;
    r.Qg(lim) = gen(lim, QG);
    r.Pg(~on) = 0; r.Qg(~on) = 0;
    r.qmode = qmode;
    r.ref_gen = ref_gen;
    r.losses_mw = sum(branch_s(:, PF) + branch_s(:, PT));
    return;
  end
end
end
