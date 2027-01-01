#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Rootless Linux x86_64 Desktop GUI build for Atlas Forge 5.2.5 LTS (0 GPUs, 0 sudo).
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORKROOT="${WORKROOT:-${PWD}/build_workspace}"
BLENDER_SRC="${BLENDER_SRC:-${WORKROOT}/blender}"
LIBDIR="${LIBDIR:-${WORKROOT}/lib/linux_x64}"
BUILD_DIR="${BUILD_DIR:-${WORKROOT}/build_desktop}"
INSTALL_DIR="${INSTALL_DIR:-${WORKROOT}/install_desktop}"
THREADS="${THREADS:-$(nproc)}"
CC_BIN="${CC_BIN:-gcc-14}"
CXX_BIN="${CXX_BIN:-g++-14}"

if [[ ! -d "${BLENDER_SRC}" ]]; then
  echo "ERROR: Upstream Blender v5.2.5 checkout not found at ${BLENDER_SRC}" >&2
  echo "Clone https://projects.blender.org/blender/blender.git @ 5f2fd03c4701bff02694e06c861d9a4658155710," >&2
  echo "run 'git lfs pull', and apply ${REPO_DIR}/source/atlas-forge-5.2.5-upstream-diff.patch first." >&2
  exit 1
fi

if [[ ! -d "${LIBDIR}" ]]; then
  echo "ERROR: Precompiled Blender Linux x64 libraries not found at ${LIBDIR}" >&2
  echo "Clone https://projects.blender.org/blender/lib-linux_x64.git @ 754e07f9c992d03370bf944e66d9fb03177b0fc0 and run 'git lfs pull'." >&2
  exit 1
fi

CMAKE_EXTRA=()
if [[ -n "${SYSROOT:-}" ]]; then
  export CPATH="${SYSROOT}/usr/include${CPATH:+:${CPATH}}"
  export LIBRARY_PATH="${SYSROOT}/usr/lib/x86_64-linux-gnu${LIBRARY_PATH:+:${LIBRARY_PATH}}"
  export PKG_CONFIG_PATH="${SYSROOT}/usr/lib/x86_64-linux-gnu/pkgconfig:${SYSROOT}/usr/share/pkgconfig${PKG_CONFIG_PATH:+:${PKG_CONFIG_PATH}}"
  CMAKE_EXTRA+=(
    "-DCMAKE_PREFIX_PATH=${SYSROOT}/usr"
    "-DCMAKE_INCLUDE_PATH=${SYSROOT}/usr/include"
    "-DCMAKE_LIBRARY_PATH=${SYSROOT}/usr/lib/x86_64-linux-gnu"
  )
fi
if command -v ccache >/dev/null 2>&1; then
  CMAKE_EXTRA+=("-DCMAKE_C_COMPILER_LAUNCHER=ccache" "-DCMAKE_CXX_COMPILER_LAUNCHER=ccache")
fi

export CUDA_VISIBLE_DEVICES=""
PREFIX_MAP_FLAGS="-ffile-prefix-map=${WORKROOT}=. -ffile-prefix-map=${BLENDER_SRC}=. -ffile-prefix-map=${LIBDIR}=lib/linux_x64"

echo "[1/3] Configuring CMake (Atlas Forge default from patch, Wayland+X11, Vulkan+OpenGL, Manifold ON, Cycles CPU Embree) ..."
cmake -S "${BLENDER_SRC}" -B "${BUILD_DIR}" -G Ninja \
  -DCMAKE_C_COMPILER="${CC_BIN}" \
  -DCMAKE_CXX_COMPILER="${CXX_BIN}" \
  -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_C_FLAGS_RELEASE="-O3 -DNDEBUG ${PREFIX_MAP_FLAGS}" \
  -DCMAKE_CXX_FLAGS_RELEASE="-O3 -DNDEBUG ${PREFIX_MAP_FLAGS}" \
  -DCMAKE_INSTALL_PREFIX="${INSTALL_DIR}" \
  -DLIBDIR="${LIBDIR}" \
  "${CMAKE_EXTRA[@]}" \
  -DWITH_HEADLESS=OFF \
  -DWITH_GHOST_X11=ON \
  -DWITH_GHOST_WAYLAND=ON \
  -DWITH_GHOST_WAYLAND_DYNLOAD=ON \
  -DWITH_GHOST_WAYLAND_LIBDECOR=OFF \
  -DWITH_GHOST_WAYLAND_DBUS=OFF \
  -DWITH_VULKAN_BACKEND=ON \
  -DWITH_OPENGL_BACKEND=ON \
  -DWITH_CYCLES=ON \
  -DWITH_CYCLES_OSL=OFF \
  -DWITH_CYCLES_EMBREE=ON \
  -DWITH_CYCLES_DEVICE_CUDA=OFF \
  -DWITH_CYCLES_DEVICE_OPTIX=OFF \
  -DWITH_CYCLES_DEVICE_HIP=OFF \
  -DWITH_CYCLES_DEVICE_ONEAPI=OFF \
  -DWITH_MANIFOLD=ON \
  -DWITH_AUDASPACE=OFF \
  -DWITH_CODEC_FFMPEG=OFF \
  -DWITH_CODEC_SNDFILE=OFF \
  -DWITH_OPENAL=OFF \
  -DWITH_PULSEAUDIO=OFF \
  -DWITH_JACK=OFF \
  -DWITH_SDL=OFF \
  -DWITH_OPENXR=OFF \
  -DWITH_INPUT_NDOF=OFF \
  -DWITH_DOC_MANPAGE=OFF \
  -DWITH_INSTALL_PORTABLE=ON

echo "[2/3] Building & installing with ninja -j${THREADS} ..."
ninja -C "${BUILD_DIR}" -j"${THREADS}" install

BLENDER_BIN="${INSTALL_DIR}/blender"
test -x "${BLENDER_BIN}"

echo "[3/3] Running offline startup & operator smoke test ..."
"${BLENDER_BIN}" --background --version
"${BLENDER_BIN}" -b --factory-startup --python-exit-code 1 --python-expr "
import bpy, atlas_omni
for op in ('mode_toggle', 'omni_focus', 'omni_sketch', 'toggle_ledger', 'load_hero_scene', 'audit_mesh', 'repair_mesh', 'omni_health', 'reload_ui_tokens', 'free_camera_toggle', 'level_horizon', 'meshmixer_mouse_toggle'):
    assert hasattr(bpy.ops.atlas, op), f'missing atlas.{op}'
assert bpy.ops.atlas.load_hero_scene() == {'FINISHED'}
print('ATLAS_FORGE_DESKTOP_GUI_SMOKE_PASS', bpy.app.version_string)
"
