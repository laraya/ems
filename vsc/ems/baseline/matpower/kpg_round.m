function r = kpg_round(mpc, V0, opt)
%KPG_ROUND  One Newton-Raphson power flow with the given bus types, no reactive limits.
%   R = KPG_ROUND(MPC, V0, OPT)
%
%   Used to replay, round by round, MATPOWER's pf.enforce_q_lims (see
%   ems/baseline/q_rounds.py): units already converted to PQ are given as
%   fixed injections by the caller.
%
%   MPC  MATPOWER case with bus types set, consecutive bus numbers 1..nb
%   V0   nb x 1 complex start voltages
%   OPT  struct: tol, max_it
%
%   R    struct: success, V, Pg, Qg
define_constants;
mpc.bus(:, VM) = abs(V0); mpc.bus(:, VA) = angle(V0) * 180 / pi;
mpopt = mpoption('verbose', 0, 'out.all', 0, 'pf.alg', 'NR', 'pf.tol', opt.tol, ...
                 'pf.nr.max_it', opt.max_it, 'pf.enforce_q_lims', 0);
res = runpf(mpc, mpopt);
r.success = res.success;
r.V = res.bus(:, VM) .* exp(1j * res.bus(:, VA) * pi / 180);
r.Pg = res.gen(:, PG); r.Qg = res.gen(:, QG);
end
