"use client";
/**
 * 顶栏「功能导览」按钮：点击唤起 8 步高亮引导。
 * 与「使用手册」同一套事件机制（window 自定义事件），不引入额外状态。
 */
import { RadarIcon } from "./icons";

export default function TourNavButton() {
  return (
    <button type="button" data-tour-nav
      onClick={() => window.dispatchEvent(new CustomEvent("open-feature-tour"))}>
      <span className="ic"><RadarIcon size={15} /></span>
      <span>功能导览</span>
    </button>
  );
}
