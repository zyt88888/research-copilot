import type { Metadata, Viewport } from "next";
import "./globals.css";
import Link from "next/link";
import UserMenu from "../components/UserMenu";
import OnboardGuard from "../components/OnboardGuard";
import FeatureTour from "../components/FeatureTour";
import HelpNavButton from "../components/HelpNavButton";
import TourNavButton from "../components/TourNavButton";
import HelpFloat from "../components/HelpFloat";
import {
  LibraryIcon, RadarIcon, ChatIcon, GraphIcon, CompareIcon,
  PenToolIcon, BotIcon, MicroscopeIcon,
} from "../components/icons";

export const metadata: Metadata = {
  description: "PDF 细粒度解析、抗幻觉 RAG、引用图谱、翻译、Copilot、Agent 闭环",
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
};

// 暖橙波普：真实双色图标 + 异形底座，全站统一暖橙色调
const nav: { href: string; label: string; Icon: typeof LibraryIcon }[] = [
  { href: "/", label: "文库", Icon: LibraryIcon },
  { href: "/track", label: "追踪推荐", Icon: RadarIcon },
  { href: "/chat", label: "问答", Icon: ChatIcon },
  { href: "/graph", label: "引用图谱", Icon: GraphIcon },
  { href: "/compare", label: "版本比对", Icon: CompareIcon },
  { href: "/copilot", label: "Copilot", Icon: PenToolIcon },
  { href: "/agent", label: "Agent", Icon: BotIcon },
];

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="zh-CN">
      <body>
        <header className="topbar">
          <div className="brand"><span className="brand-ic"><MicroscopeIcon size={16} /></span> 科研小助手 <span className="tag">Agent</span></div>
          <nav className="nav" data-tour="nav">
            {nav.map(({ href, label, Icon }) => (
              <Link key={href} href={href} className="nav-icon-link">
                <span className="ic"><Icon size={15} /></span>
                <span>{label}</span>
              </Link>
            ))}
            <HelpNavButton />
            <TourNavButton />
          </nav>
          <div id="health" className="health">…</div>
          <UserMenu />
        </header>
        <OnboardGuard />
        <main>{children}</main>
        <FeatureTour />
        <HelpFloat />
        <script src="/health.js" defer />
      </body>
    </html>
  );
}
