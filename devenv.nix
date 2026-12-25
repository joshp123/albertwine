{ pkgs, ... }:

{
  cachix.enable = false;

  packages = [
    (pkgs.python313.withPackages (ps: [
      ps.brotli
      ps.curl-cffi
      ps.fonttools
      ps.playwright
      ps.pypdf
      ps.pytest
      ps.websockets
    ]))
    pkgs.brotli
    pkgs.esbuild
    pkgs.nodejs
  ];

  enterShell = ''
    if [ "$(git rev-parse --is-inside-work-tree 2>/dev/null)" = true ] &&
       [ -d .githooks ] &&
       [ "$(git config --local --get core.hooksPath)" != .githooks ]; then
      git config core.hooksPath .githooks
    fi
  '';
}
