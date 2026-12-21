import Link from "next/link";
import { HELP_SECTIONS } from "../../lib/helpSections";
import { HelpText } from "../../components/HelpText";
import { BookIcon } from "../../components/icons";

export const metadata = { title: "使用手册 · 科研小助手" };

export default function HelpPage() {
  return (
    <div className="grid">
      <section className="card">
        <h1 style={{ marginTop: 0, fontSize: 22, display: "flex", alignItems: "center", gap: 8 }}>
          <span style={{ display: "inline-flex", color: "var(--brand)" }}><BookIcon size={22} /></span>
          科研小助手使用手册
        </h1>
        <p style={{ color: "var(--ink-3)", fontSize: 13, lineHeight: 1.8 }}>
          从上传到阅读、分类、问答和引用图谱的完整操作流程。遇到问题先看第 8 节。
        </p>
        <nav style={{ display: "flex", flexWrap: "wrap", gap: 8, margin: "12px 0" }}>
          {HELP_SECTIONS.map(s => (
            <a key={s.id} className="btn ghost" href={`#${s.id}`}
              style={{ fontSize: 12, padding: "4px 10px" }}>{s.title.split(" ")[0]} {s.title.split(" ")[1]}</a>
          ))}
        </nav>
      </section>

      {HELP_SECTIONS.map(s => (
        <section className="card" id={s.id} key={s.id}>
          <h2 style={{ marginTop: 0, fontSize: 17 }}>{s.title}</h2>
          <ul style={{ paddingLeft: 20, margin: 0, lineHeight: 1.9, fontSize: 14 }}>
            {s.body.map((line, i) => <li key={i}><HelpText text={line} size={16} /></li>)}
          </ul>
        </section>
      ))}

      <section className="card">
        <Link className="btn" href="/">返回文库</Link>
      </section>
    </div>
  );
}
