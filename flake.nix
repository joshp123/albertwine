{
  description = "Albert Wine & Beerculator: Pareto-frontier supermarket wine and beer trackers";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  };

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" "aarch64-darwin" "x86_64-darwin" ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
    in
    {
      packages = forAllSystems (pkgs:
        let
          py = pkgs.python313;
          pkg = py.pkgs.buildPythonApplication {
            pname = "albertwine";
            version = "0.1.0";
            pyproject = true;
            src = self;
            build-system = [ py.pkgs.hatchling ];
            dependencies = [ py.pkgs.curl-cffi py.pkgs.pypdf py.pkgs.websockets ];
            nativeCheckInputs = [ py.pkgs.pytest ];
            checkPhase = ''
              runHook preCheck
              pytest
              python3 scripts/check_tokens.py --skip-repo-data
              runHook postCheck
            '';
          };
        in
        {
          default = pkg;
          albertwine = pkg;
        });

      apps = forAllSystems (pkgs: {
        default = {
          type = "app";
          program = "${self.packages.${pkgs.stdenv.hostPlatform.system}.default}/bin/albertwine";
        };
      });

      devShells = forAllSystems (pkgs: {
        default = pkgs.mkShell {
          packages = [
            (pkgs.python313.withPackages (ps: [
              ps.pytest
              ps.pypdf
              ps.playwright
              ps.curl-cffi
              ps.websockets
            ]))
            pkgs.nodejs
            pkgs.uv
          ];
        };
      });

      checks = forAllSystems (pkgs: {
        package = self.packages.${pkgs.stdenv.hostPlatform.system}.default;
      });
    };
}
