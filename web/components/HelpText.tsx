import type { ReactNode } from "react";
import { BookIcon, BotIcon, ChatIcon, CompareIcon, GraphIcon,
  LibraryIcon, MicroscopeIcon, PenToolIcon } from "./icons";

/**
 * 手册正文里的小图标：与顶部导航同一套 Phosphor 双色图标（形状一致），
 * 用品牌色着色（加颜色）。在悬浮手册卡片与 /help 独立页共用。
 */
const EMOJI_ICONS: Record<string, (size: number) => ReactNode> = {
  "📚": (s) => <LibraryIcon size={s} />,
  "📖": (s) => <BookIcon size={s} />,
  "💬": (s) => <ChatIcon size={s} />,
  "⚖": (s) => <CompareIcon size={s} />,
  "⚖️": (s) => <CompareIcon size={s} />,
  "✍": (s) => <PenToolIcon size={s} />,
  "✍️": (s) => <PenToolIcon size={s} />,
  "🤖": (s) => <BotIcon size={s} />,
  "🕸": (s) => <GraphIcon size={s} />,
  "🕸️": (s) => <GraphIcon size={s} />,
  "🔬": (s) => <MicroscopeIcon size={s} />,
  "📊": (s) => <GraphIcon size={s} />,
};

const SPLIT_RE = /(📚|📖|💬|⚖️?|✍️?|🤖|🕸️?|🔬|📊)/g;

export function HelpText({ text, size = 15 }: { text: string; size?: number }) {
  const parts = (text || "").split(SPLIT_RE);
  return (
    <>
      {parts.map((p, i) => {
        const fn = EMOJI_ICONS[p];
        if (fn) {
          return (
            <span key={i} style={{ display: "inline-flex", verticalAlign: "-2px",
              margin: "0 2px", color: "var(--brand)" }}>
              {fn(size)}
            </span>
          );
        }
        return <span key={i}>{p}</span>;
      })}
    </>
  );
}
