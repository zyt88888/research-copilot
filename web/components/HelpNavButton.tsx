"use client";
/** 导航栏「使用手册」按钮：点击唤起悬浮卡片，而不是跳转页面。 */
import { BookIcon } from "./icons";

export default function HelpNavButton() {
  return (
    <button type="button" data-help-nav
      onClick={() => window.dispatchEvent(new CustomEvent("open-help"))}>
      <span className="ic"><BookIcon size={15} /></span>
      <span>使用手册</span>
    </button>
  );
}
