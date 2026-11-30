#!/usr/bin/env bash
# Install the Ipopt executable (with the AMPL/ASL interface Pyomo uses) from
# conda-forge into a private prefix, without needing conda.
#
#   tools/install_ipopt.sh [prefix]      (default: ~/.local/ems-solvers)
#
# Prints the path to export as IPOPT_EXECUTABLE.
set -euo pipefail
PREFIX=${1:-$HOME/.local/ems-solvers}
MM_VERSION=${MM_VERSION:-2.10.0-0}
mkdir -p "$PREFIX"
cd "$PREFIX"
if [ ! -x mm/bin/micromamba ]; then
  curl -fsSL -o mm.tar.bz2 "https://conda.anaconda.org/conda-forge/linux-64/micromamba-${MM_VERSION}.tar.bz2"
  mkdir -p mm && tar -xjf mm.tar.bz2 -C mm && rm mm.tar.bz2
fi
MAMBA_ROOT_PREFIX="$PREFIX/mamba" mm/bin/micromamba create -y -q -p "$PREFIX/ipopt-env" -c conda-forge "ipopt=3.14"
"$PREFIX/ipopt-env/bin/ipopt" --version
echo "export IPOPT_EXECUTABLE=$PREFIX/ipopt-env/bin/ipopt"
