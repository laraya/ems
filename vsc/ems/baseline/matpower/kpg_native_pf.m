function r = kpg_native_pf(mpc, ref_gen, V0, opt)
%KPG_NATIVE_PF  Baseline AC power flow of KPG 193 with MATPOWER's own runpf.
%   R = KPG_NATIVE_PF(MPC, REF_GEN, V0, OPT)
%
%   No outer loops of this package: Newton-Raphson with a single slack at the
%   bus of unit REF_GEN and MATPOWER's own reactive-limit enforcement
%   (pf.enforce_q_lims = OPT.enforce_q): violating units become PQ and stay PQ;
%   when the slack bus is converted MATPOWER picks the first PV bus as new slack.
%
%   MPC     MATPOWER case, consecutive bus numbers 1..nb, hourly data set
%   REF_GEN index of the reference unit (1-based)
%   V0      nb x 1 complex start voltages, or [] for a flat start
%   OPT     struct: tol, max_it, enforce_q
%
%   R       struct: success, V, Pg, Qg, ref_gen (first unit at the final slack
%           bus), losses_mw, n_nr_it

define_constants;
on = mpc.gen(:, GEN_STATUS) > 0;
gb = mpc.gen(:, GEN_BUS);
mpc.bus(:, BUS_TYPE) = PQ;
mpc.bus(gb(on), BUS_TYPE) = PV;
mpc.bus(gb(ref_gen), BUS_TYPE) = REF;
if isempty(V0)
  mpc.bus(:, VM) = 1; mpc.bus(:, VA) = 0;
else
  mpc.bus(:, VM) = abs(V0); mpc.bus(:, VA) = angle(V0) * 180 / pi;
end
mpopt = mpoption('verbose', 0, 'out.all', 0, 'pf.alg', 'NR', 'pf.tol', opt.tol, ...
                 'pf.nr.max_it', opt.max_it, 'pf.enforce_q_lims', opt.enforce_q);
r.n_nr_it = 0;
try
  res = runpf(mpc, mpopt);
catch err
  % e.g. every PV bus converted to PQ by the Q-limit enforcement, so that no
  % slack candidate is left: MATPOWER 8 raises an error, counted as failed
  r.success = false;
  r.error = err.message;
  return;
end
r.success = res.success;
r.n_nr_it = res.iterations;
if ~res.success
  return;
end
r.V = res.bus(:, VM) .* exp(1j * res.bus(:, VA) * pi / 180);
r.Pg = res.gen(:, PG); r.Qg = res.gen(:, QG);
r.Pg(~on) = 0; r.Qg(~on) = 0;
refbus = find(res.bus(:, BUS_TYPE) == REF, 1);
r.ref_gen = find(on & gb == refbus, 1);
if isempty(r.ref_gen), r.ref_gen = ref_gen; end
r.losses_mw = sum(res.branch(:, PF) + res.branch(:, PT));
end
