{ self }:
{
  config,
  lib,
  pkgs,
  ...
}:

let
  cfg = config.services.hints;
in
{
  options.services.hints = {
    enable = lib.mkEnableOption "hints, keyboard-driven GUI navigation";

    package = lib.mkOption {
      type = lib.types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.hints;
      defaultText = lib.literalMD "the `hints` package from this flake";
      description = "The hints package to use.";
    };

    users = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      example = [ "alice" ];
      description = ''
        Users to add to the `uinput` and `input` groups. hints needs write
        access to `/dev/uinput` to synthesise mouse events, and reads the
        keyboards in `/dev/input` while something is dragged on Wayland.
      '';
    };

    daemon = {
      enable = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = ''
          Run `hintsd` as a systemd user service. The daemon keeps GTK/AT-SPI
          warm so that triggering hints is fast.
        '';
      };

      wantedBy = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [ "graphical-session.target" ];
        example = [ "default.target" ];
        description = ''
          Targets that pull in the `hintsd` user service. The default only
          works if your session sets up `graphical-session.target` (GNOME, KDE,
          sway/Hyprland via uwsm or their systemd integration). Use
          `default.target` for sessions that do not.
        '';
      };
    };

    accessibility = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        Set the AT-SPI accessibility environment variables that the AT-SPI
        backend needs in order to enumerate GUI elements.
      '';
    };
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ cfg.package ];

    # /dev/uinput, used to synthesise clicks, scrolls and pointer moves.
    # This loads the module and gives the `uinput` group access to the device.
    hardware.uinput.enable = true;

    users.users = lib.genAttrs cfg.users (_: {
      extraGroups = [ "uinput" "input" ];
    });

    environment.sessionVariables = lib.mkIf cfg.accessibility {
      ACCESSIBILITY_ENABLED = "1";
      GNOME_ACCESSIBILITY = "1";
      GTK_MODULES = "gail:atk-bridge";
      OOO_FORCE_DESKTOP = "gnome";
      QT_ACCESSIBILITY = "1";
      QT_LINUX_ACCESSIBILITY_ALWAYS_ON = "1";
    };

    # The AT-SPI bus that the accessibility backend talks to.
    services.gnome.at-spi2-core.enable = true;

    systemd.user.services.hintsd = lib.mkIf cfg.daemon.enable {
      description = "Hints daemon";
      documentation = [ "https://github.com/AlfredoSequeida/hints" ];
      wantedBy = cfg.daemon.wantedBy;
      partOf = lib.optional (builtins.elem "graphical-session.target" cfg.daemon.wantedBy) "graphical-session.target";
      after = [ "graphical-session.target" ];
      # Keep retrying, the display may not be ready on the first attempts.
      unitConfig.StartLimitIntervalSec = 0;
      # hintsd runs the compositor's own tools (swaymsg, hyprctl, niri, ...).
      # NixOS services get a minimal PATH, so use the one from the user's profiles.
      environment.PATH = lib.mkForce (
        lib.concatStringsSep ":" [
          "/run/wrappers/bin"
          "%h/.nix-profile/bin"
          "/etc/profiles/per-user/%u/bin"
          "/run/current-system/sw/bin"
        ]
      );
      serviceConfig = {
        Type = "simple";
        ExecStart = lib.getExe' cfg.package "hintsd";
        Restart = "always";
        RestartSec = "1s";
      };
    };
  };
}
