export type LlmStatus = {
  primary?: string;
  providers?: Record<string, {
    usable?: boolean;
    healthy?: boolean;
    models?: string[];
  }>;
};

export function ModelSwitcher({
  status,
  activeProvider,
  activeModel,
  activeUsable,
  activeModels,
  busy,
  onChange,
}: {
  status: LlmStatus | null;
  activeProvider?: string;
  activeModel?: string;
  activeUsable?: boolean;
  activeModels?: string[];
  busy: boolean;
  onChange: (provider: string, model: string) => Promise<void>;
}) {
  const fromRouter = Object.entries(status?.providers || {}).flatMap(([provider, cfg]) => {
    if (!cfg.usable) return [];
    return (cfg.models || []).map((model) => ({ provider, model }));
  });
  const activeModelList = activeModels || [];
  const fallbackActive = activeUsable && activeProvider
    ? (activeModelList.length ? activeModelList : activeModel ? [activeModel] : []).map((model) => ({
        provider: activeProvider,
        model,
      }))
    : [];
  const seen = new Set<string>();
  const usableModels = [...fromRouter, ...fallbackActive].filter((item) => {
    const key = `${item.provider}::${item.model}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
  const value = usableModels.some((m) => m.provider === activeProvider && m.model === activeModel)
    ? `${activeProvider}::${activeModel}`
    : "";

  return (
    <select
      className="model-switcher"
      value={value}
      disabled={busy || usableModels.length === 0}
      title={usableModels.length ? "切换到已实测可用的模型" : "没有已实测可用的模型"}
      onChange={(event) => {
        const [provider, model] = event.target.value.split("::");
        if (provider && model) void onChange(provider, model);
      }}
    >
      {usableModels.length === 0 ? (
        <option value="">无可用模型</option>
      ) : (
        usableModels.map((item) => (
          <option key={`${item.provider}:${item.model}`} value={`${item.provider}::${item.model}`}>
            {modelOptionLabel(item.provider, item.model)}
          </option>
        ))
      )}
    </select>
  );
}

function modelOptionLabel(provider: string, model: string): string {
  const providerLabels: Record<string, string> = {
    minimax: "MiniMax",
    "minimax-cn": "MiniMax",
    xiaomi: "MiMo",
    "xiaomi-cn": "MiMo",
    openai: "OpenAI",
    anthropic: "Claude",
  };
  const providerLabel = providerLabels[provider] || provider;
  return `${providerLabel} · ${model}`;
}
