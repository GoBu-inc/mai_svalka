import { Cpu, ShieldAlert } from "lucide-react";
import type { AdminLlmBudget } from "../../api/admin";

function pct(used: number, max: number): number {
  if (max <= 0) return 0;
  return Math.max(0, Math.min(100, Math.round((used / max) * 100)));
}

function barColor(percent: number): string {
  if (percent >= 90) return "bg-signal-red";
  if (percent >= 70) return "bg-signal-amber";
  return "bg-[#0EA5E9]";
}

export default function DeepSeekQuotaCards({ budget }: { budget: AdminLlmBudget }) {
  const textPct = pct(budget.text_calls, budget.max_text_calls_per_day);
  const visionPct = pct(budget.vision_calls, budget.max_vision_calls_per_day);
  const yuanPct = pct(budget.yuan, budget.max_daily_yuan);

  return (
    <>
      {budget.blocked && (
        <div className="flex items-start gap-2.5 border border-signal-red/50 bg-signal-red/10 px-4 py-3 text-xs text-signal-red">
          <ShieldAlert size={16} className="mt-0.5 shrink-0" />
          <div>
            <p className="font-semibold">Фоновый стоп-кран DeepSeek активен</p>
            <p className="mt-0.5 text-signal-red/90">{budget.block_reason}</p>
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-4">
        <div className="tech-panel p-4">
          <div className="flex items-center justify-between text-xs text-ink-dim">
            <span className="font-mono uppercase">Text calls (фон)</span>
            <span className="font-mono text-[#38BDF8]">{textPct}%</span>
          </div>
          <p className="mt-2 font-mono text-xl font-bold text-ink">
            {budget.text_calls}{" "}
            <span className="text-xs font-normal text-ink-dim">
              / {budget.max_text_calls_per_day}
            </span>
          </p>
          <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-[2px] bg-surface-2">
            <div className={`h-full ${barColor(textPct)}`} style={{ width: `${textPct}%` }} />
          </div>
        </div>

        <div className="tech-panel p-4">
          <div className="flex items-center justify-between text-xs text-ink-dim">
            <span className="font-mono uppercase">Vision calls (фон)</span>
            <span className="font-mono text-[#38BDF8]">{visionPct}%</span>
          </div>
          <p className="mt-2 font-mono text-xl font-bold text-ink">
            {budget.vision_calls}{" "}
            <span className="text-xs font-normal text-ink-dim">
              / {budget.max_vision_calls_per_day}
            </span>
          </p>
          <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-[2px] bg-surface-2">
            <div className={`h-full ${barColor(visionPct)}`} style={{ width: `${visionPct}%` }} />
          </div>
        </div>

        <div className="tech-panel p-4">
          <div className="flex items-center justify-between text-xs text-ink-dim">
            <span className="font-mono uppercase">Расход ¥ (фон)</span>
            <span className="font-mono text-[#38BDF8]">{yuanPct}%</span>
          </div>
          <p className="mt-2 font-mono text-xl font-bold text-ink">
            {budget.yuan.toFixed(4)}¥{" "}
            <span className="text-xs font-normal text-ink-dim">
              / {budget.max_daily_yuan.toFixed(2)}¥
            </span>
          </p>
          <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-[2px] bg-surface-2">
            <div className={`h-full ${barColor(yuanPct)}`} style={{ width: `${yuanPct}%` }} />
          </div>
        </div>

        <div className="tech-panel p-4">
          <div className="flex items-center justify-between text-xs text-ink-dim">
            <span className="font-mono uppercase">Cache hit / Live AI</span>
            <Cpu size={14} className="text-[#38BDF8]" />
          </div>
          <p className="mt-2 font-mono text-xl font-bold text-ink">
            {(budget.cache_hit_rate * 100).toFixed(1)}%
          </p>
          <p className="mt-1.5 font-mono text-[11px] text-ink-muted">
            Live /search/ai: {budget.live_calls} вызов. · {budget.live_yuan.toFixed(4)}¥
          </p>
          <p className="mt-0.5 font-mono text-[10px] text-ink-dim">
            in {budget.prompt_tokens} / hit {budget.prompt_cache_hit_tokens} / out{" "}
            {budget.completion_tokens}
          </p>
        </div>
      </div>
    </>
  );
}
