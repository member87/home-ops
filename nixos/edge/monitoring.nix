# node-exporter and a Prometheus agent that remote-writes through the FRP tunnel (frps
# proxy port 9091 on loopback) to the cluster's Prometheus. The job and instance labels
# stay those of the Lightsail box, which the alert rules, dashboards and Jevil's health
# checks select on.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  textfileDir = "/run/prometheus-node-exporter";

  # comin skips the switch when a commit builds the system it already runs (a flake input
  # the host does not use), so comin_deployment_info stays on the older commit and comin's
  # own metrics never mention the new one. comin_built_info carries the builder's last
  # generation from `comin status`, and whether its system is the one deployed, so Jevil can
  # tell such a merge is live.
  builtInfo = ''
    .builder.generation as $g
    | .deployer.deployment as $d
    | "# HELP comin_built_info The generation comin last built; deployed is whether its system is the one comin last switched to.",
      "# TYPE comin_built_info gauge",
      if ($g.main_commit_id // "") == "" then empty else
        "comin_built_info{commit_id=\"\($g.main_commit_id)\",eval_status=\"\($g.eval_status // "")\",build_status=\"\($g.build_status // "")\",deployed=\"\(($g.out_path // "") != "" and $g.out_path == $d.generation.out_path and $d.status == "done")\"} 1"
      end
  '';
in
{
  services.prometheus.exporters.node = {
    enable = true;
    listenAddress = "127.0.0.1";
    port = 9100;
    extraFlags = [ "--collector.textfile.directory=${textfileDir}" ];
  };

  systemd.tmpfiles.rules = [ "d ${textfileDir} 0755 root root -" ];

  systemd.services.comin-built-info = {
    description = "Write comin's last built generation for node-exporter";
    after = [ "comin.service" ];
    path = [
      config.services.comin.package
      pkgs.jq
    ];
    serviceConfig.Type = "oneshot";
    script = ''
      comin status --json | jq -r ${lib.escapeShellArg builtInfo} > ${textfileDir}/comin.prom.tmp
      mv ${textfileDir}/comin.prom.tmp ${textfileDir}/comin.prom
    '';
  };

  systemd.timers.comin-built-info = {
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnBootSec = "1min";
      OnUnitActiveSec = "30s";
      AccuracySec = "5s";
    };
  };

  services.prometheus = {
    enable = true;
    enableAgentMode = true;
    listenAddress = "127.0.0.1";
    port = 9090;
    globalConfig.scrape_interval = "15s";
    scrapeConfigs = [
      {
        job_name = "aws-edge-node";
        static_configs = [
          {
            targets = [ "127.0.0.1:9100" ];
            labels.instance = "aws-edge";
          }
        ];
      }
      {
        job_name = "aws-edge-prometheus-agent";
        static_configs = [
          {
            targets = [ "127.0.0.1:9090" ];
            labels.instance = "aws-edge";
          }
        ];
      }
      # Which commit comin has deployed, for Jevil's "live" check.
      {
        job_name = "aws-edge-comin";
        static_configs = [
          {
            targets = [ "127.0.0.1:4243" ];
            labels.instance = "aws-edge";
          }
        ];
      }
    ];
    remoteWrite = [ { url = "http://127.0.0.1:9091/api/v1/write"; } ];
  };
}
