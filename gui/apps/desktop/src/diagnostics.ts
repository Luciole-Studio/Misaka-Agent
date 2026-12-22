export type Stage = "integrity" | "boot" | "incompatible" | "timeout" | "window" | "offline" | "shutdown" | "migration";

export const guidance: Record<Stage, string> = {
  integrity: "安装文件缺失、已更改或不适用于本机。请核实安装包并重新安装。",
  migration: "本机数据未完成升级。请退出，检查可用空间和配置目录权限，再使用先前的程序与对应数据。请勿删除备份。",
  boot: "本机服务未能启动。请检查配置目录权限和可用磁盘空间。",
  incompatible: "界面与本机服务的版本不兼容。请安装同一套完整应用。",
  timeout: "等待本机服务超时。请确认安装文件可用，然后重试。",
  window: "界面未能加载。重新打开界面不会重复发送提问。",
  offline: "本机服务意外中断。重连后请核对任务记录，应用不会自动重发。",
  shutdown: "尚未确认停止。请返回应用检查任务状态，稍后再试。"
};

export function localizedGuidance(locale: string): Record<Stage,string> {
  if (locale === "ja") return {
    integrity:"インストールファイルを確認できません。配布元を確認し、再インストールしてください。",
    migration:"データ移行を完了できません。空き容量と権限を確認し、以前のバージョンと対応するバックアップを使用してください。",
    boot:"ローカル研究サービスを起動できません。空き容量とフォルダーの権限をご確認ください。",
    incompatible:"画面とローカルサービスのバージョンが一致しません。配布版を再インストールしてください。",
    timeout:"起動がタイムアウトしました。インストールファイルを確認して再試行してください。",
    window:"画面を開けません。再試行しても質問は再送信されません。",
    offline:"サービスが終了しました。再接続後に記録を確認してください。自動再送信は行いません。",
    shutdown:"処理の停止を確認できません。実行状況を確認してください。"
  };
  if (locale === "en") return {
    integrity:"Installation files are missing or incompatible. Verify the source and reinstall.",
    migration:"Migration failed. Check storage and permissions. Preserve backups and use the matching prior version.",
    boot:"Cannot start the local service. Check available storage and folder permissions.",
    incompatible:"Interface and local service versions differ. Reinstall the matching application.",
    timeout:"Startup timed out. Check the installed files and retry.",
    window:"The interface could not load. Retrying does not resubmit your question.",
    offline:"The local service stopped. Check task history after reconnecting. Nothing will be resubmitted.",
    shutdown:"Could not confirm shutdown. Check active tasks and try again."
  };
  return guidance;
}

// Allowlist only. Never serialize errors, environment, process output or paths.
export function diagnosticText(stage: Stage, guiVersion: string, locale = "zh-CN", stable = false) {
  return JSON.stringify({
    timestamp: new Date().toISOString(), stage, guidance: localizedGuidance(locale)[stage],
    guiVersion, apiMajor: 1, platform: process.platform, arch: process.arch,
    electronVersion: process.versions.electron, build: stable
      ? (process.platform==="darwin" ? "developer-id-notarized" : process.platform==="linux" ? "ed25519-manifest" : "authenticode")
      : process.platform === "darwin" ? "adhoc-internal" : "unsigned-internal"
  }, null, 2) + "\n";
}
