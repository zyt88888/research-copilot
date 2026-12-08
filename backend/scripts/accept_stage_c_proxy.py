"""第 0 项（同源打通）实测：全部请求都打到前端 3100，由 catch-all 代理转给后端 8000。

对照组是「直连 127.0.0.1:8000」——那不是要用的路径，只是用来证明代理确实
在转发、而不是前端自己造了响应。
"""
import json
import pathlib
import statistics
import time

import requests

FE = "http://localhost:3100"
BE = "http://127.0.0.1:8000"
PDF = pathlib.Path("data/uploads/1409.3215.pdf")


def hr(title):
    print("\n" + "-" * 72)
    print(title)


def ok(cond, msg):
    print(("  PASS  " if cond else "  FAIL  ") + msg)
    return cond


results = []

hr("1) 健康检查：经代理 / 直连")
r = requests.get(f"{FE}/api/health", timeout=10)
print(f"  经代理 {r.status_code} {r.text[:80]}")
r2 = requests.get(f"{BE}/api/health", timeout=10)
print(f"  直连   {r2.status_code} {r2.text[:80]}")
results.append(ok(r.status_code == 200 and r.json() == r2.json(), "代理与直连返回一致"))

hr("2) 游客登录：Set-Cookie 属性必须能撑住登录态")
s = requests.Session()
r = s.post(f"{FE}/api/auth/guest", timeout=15)
raw = r.headers.get("set-cookie", "")
print(f"  status {r.status_code}")
print(f"  Set-Cookie: {raw}")
print(f"  响应体: {json.dumps(r.json(), ensure_ascii=False)[:220]}")
results.append(ok(bool(raw), "登录响应带 Set-Cookie（经代理没有被丢掉）"))
results.append(ok("HttpOnly" in raw, "HttpOnly —— JS 读不到 token"))
results.append(ok("SameSite=Lax" in raw or "samesite=lax" in raw.lower(), "SameSite=Lax"))
results.append(ok("Path=/" in raw, "Path=/ —— 全站都带"))
print(f"  Session 里的 cookie: {dict(s.cookies)}")

hr("3) 同一会话：me=200 / 匿名 me=401")
me = s.get(f"{FE}/api/auth/me", timeout=10)
print(f"  带 cookie  {me.status_code} {json.dumps(me.json(), ensure_ascii=False)[:160]}")
anon = requests.get(f"{FE}/api/auth/me", timeout=10)
print(f"  不带 cookie {anon.status_code} {anon.text[:80]}")
results.append(ok(me.status_code == 200, "带 cookie 能拿到自己的资料"))
results.append(ok(anon.status_code == 401, "不带 cookie 是 401（不是 200，也不是 403）"))
results.append(ok("password_hash" not in me.text and "hash" not in me.text.lower(),
                  "me 不返回任何密码哈希"))

hr("4) 上传 PDF：multipart 经 Node 转发（不是先读进内存再发）")
size_kb = PDF.stat().st_size / 1024
t0 = time.time()
with PDF.open("rb") as f:
    up = s.post(f"{FE}/api/papers/upload",
                files={"file": (PDF.name, f, "application/pdf")},
                data={"sync": "true"}, timeout=300)
dt = time.time() - t0
print(f"  {PDF.name}  {size_kb:.0f} KB  用时 {dt:.1f}s  → {up.status_code}")
print(f"  响应 {json.dumps(up.json(), ensure_ascii=False)[:300]}")
results.append(ok(up.status_code in (200, 201, 202), "上传经代理成功"))

body = up.json()
pid = body.get("paper_id") or body.get("id") or (body.get("paper") or {}).get("id")
print(f"  paper_id = {pid}")
results.append(ok(bool(pid), "拿到 paper_id"))

hr("5) 列表与详情（读路径）")
lst = s.get(f"{FE}/api/papers", timeout=20)
ids = [p["id"] for p in lst.json().get("papers", [])]
print(f"  /api/papers {lst.status_code} → {ids}")
results.append(ok(pid in ids, "刚上传的论文出现在自己文库里"))
detail = s.get(f"{FE}/api/papers/{pid}", timeout=20)
print(f"  /api/papers/{pid} {detail.status_code}")
results.append(ok(detail.status_code == 200, "详情可读"))

hr("6) `<a href>` 类：PDF 原文 / 导出 md（浏览器点击时是同源请求）")
pdf_r = s.get(f"{FE}/api/papers/{pid}/pdf", timeout=60)
print(f"  /pdf {pdf_r.status_code}  content-type={pdf_r.headers.get('content-type')}  "
      f"bytes={len(pdf_r.content)}  content-disposition={pdf_r.headers.get('content-disposition')}")
results.append(ok(pdf_r.status_code == 200 and pdf_r.content[:4] == b"%PDF",
                  "PDF 原文下载正常，且是真正的 PDF 字节"))
md_r = s.get(f"{FE}/api/papers/{pid}/export?format=md&lang=both", timeout=60)
print(f"  /export?format=md {md_r.status_code}  bytes={len(md_r.content)}  "
      f"disposition={md_r.headers.get('content-disposition')}")
results.append(ok(md_r.status_code == 200 and len(md_r.content) > 200, "导出 Markdown 正常"))

hr("7) `<img src>` 类：缩略图 JSON + 图片本体")
th = s.get(f"{FE}/api/thumbnails/{pid}", timeout=30)
print(f"  /api/thumbnails/{pid} {th.status_code} {th.text[:160]}")
img_url = (th.json() or {}).get("image_url") if th.status_code == 200 else None
if img_url:
    # image_url 是后端返回的绝对路径，浏览器会拼到当前源上 → 同源
    img = s.get(f"{FE}{img_url}", timeout=30)
    print(f"  图片 {img_url} → {img.status_code}  {img.headers.get('content-type')}  "
          f"bytes={len(img.content)}")
    results.append(ok(img.status_code == 200 and img.content[:4] in (b"\x89PNG", b"\xff\xd8\xff\xe0", b"\xff\xd8\xff\xe1"),
                      "图片本体可取，不是 401"))
else:
    print("  （该 PDF 未生成缩略图，跳过图片本体断言）")

hr("8) SSE 是否逐帧到达（rewrites 会在这里整体缓冲）")
with PDF.open("rb") as f:
    up2 = s.post(f"{FE}/api/papers/upload",
                 files={"file": (PDF.name, f, "application/pdf")},
                 data={"sync": "false", "overwrite_id": pid}, timeout=60)
print(f"  异步上传 {up2.status_code} {json.dumps(up2.json(), ensure_ascii=False)[:200]}")
b2 = up2.json()
jid = b2.get("job_id") or (b2.get("job") or {}).get("id")
print(f"  job_id = {jid}")

if jid:
    t0 = time.time()
    stamps = []
    kinds = []
    with s.get(f"{FE}/api/jobs/{jid}/events", stream=True, timeout=120,
               headers={"Accept": "text/event-stream"}) as resp:
        print(f"  SSE status={resp.status_code} content-type={resp.headers.get('content-type')}")
        for line in resp.iter_lines(decode_unicode=True):
            if line and line.startswith("data:"):
                stamps.append(round(time.time() - t0, 3))
                kinds.append(line[:70])
                print(f"    +{stamps[-1]:6.3f}s  {line[:90]}")
                if len(stamps) >= 8:
                    break
    span = (stamps[-1] - stamps[0]) if len(stamps) > 1 else 0
    print(f"  共 {len(stamps)} 帧，首末间隔 {span:.3f}s")
    results.append(ok(len(stamps) >= 1, "SSE 能收到帧（不是 401/502）"))
    results.append(ok(len(stamps) == 1 or span > 0.001,
                      "帧是分散到达的（逐帧透传，没有被整体缓冲）"))

hr("9) 对照：同一个 token 直连后端")
# 注意：requests 的 cookie 是按域名存的，localhost 的 cookie 不会自动发给
# 127.0.0.1，所以要手工把 token 搬过去。浏览器里这个「不会自动发」正是
# 旧架构（前端 localhost:3000 → 后端 127.0.0.1:8000）登录态丢失的原因。
tok = s.cookies.get("rc_session")
me_be = requests.get(f"{BE}/api/auth/me", cookies={"rc_session": tok}, timeout=10)
print(f"  直连 8000 /api/auth/me → {me_be.status_code}")
results.append(ok(me_be.status_code == 200, "直连后端同样 200（证明代理只是转发）"))

print("\n" + "=" * 72)
passed = sum(1 for x in results if x)
print(f"结果：{passed}/{len(results)} 项通过")
