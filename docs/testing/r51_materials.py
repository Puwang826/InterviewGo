"""Fixtures for r51_ui. Synthetic files only. No sockets, URL fetching or credential reads."""
from datetime import datetime, timedelta, UTC
from uuid import uuid4
import sqlite3, json, hashlib
from contextlib import closing
import httpx

INDEX="云帆书屋 · 用户运营实习"
TITLES=["店长访谈纪要","读者问卷清洗","试阅台现场笔记","退订原因编码","夜班交接记录","社群招募复盘","问卷去偏案例","校区渠道对照","数据组抽样说明"]
TASK="只参考试阅台那份记录，帮我核对青橘卡的登记规则。"
OLD="旧版只统计首日到场，标记为白鹭线。"
NEW="新说明要分别登记首日和复访，标记为青岚线。"
HIT="青橘卡只登记回访意愿，不能当作实际复购。"
TEXTS=["门店访谈由主管主持","问卷应剔除测试账号","试阅组区分预约和到店","记录退订时间而非仅留原因","交班时要先核对当班表","邀请来自几个读者群","记录未回复样本","对照不同校区的分发量","抽样框仅含已报名读者"]
def md(i,n):
    title=TITLES[i] if i>=0 else INDEX
    key=TEXTS[i] if i>=0 else "我负责访谈记录和问卷复核，数据组负责建模"
    a=f"## {title}\n{key}。\n"
    j=0
    while len(a)<n:
        j+=1
        a+=f"第{j:03}次记录 ｜ {key}。核查第{(j%5)+1}组的预约表、值班本与回访清单，逐项核对登记时间。在北区、新馆和校园书角分别记录异常。当天共登记{8+j%16}份，样本不代表全量读者。\n"
    a=a[:n].rstrip()
    if i==2:a=a[:5760]+"\n### 手写卡片约定\n"+HIT+"\n"+a[5760:]
    return a

def small(s):
    t=s.get("text","")
    return {k:s.get(k) for k in ("id","kind","library_title","library_revision","link_only","unavailable") if k in s} | {
        "len":len(t),"head":t[:32],"sha256":hashlib.sha256(t.encode()).hexdigest(),
        "markers":[w for w in ("白鹭线","青岚线","青橘卡","只限原件") if w in t]}

class Shelf:
    def __init__(self):
        self.calls=[]
        self.path=""
        self.seeded=False
    def mock(self,r):
        args=json.loads(r.content)["messages"]
        payload=json.loads(args[-1]["content"])
        assert payload["name"]==INDEX and payload["mode"]=="prep_chat" and not self.calls
        assert payload["message"]==TASK and any(HIT in s["text"] for s in payload["sources"])
        assert "只限原件" not in str(payload) and ".invalid" not in str(payload)
        self.calls.append(dict(message=payload["message"],sources=list(map(small,payload["sources"]))))
        fields={"reply":HIT+"面试时可以分开讲读者表达的意愿和后续实际行为。"}
        return httpx.Response(200,json={"choices":[{"message":{"content":json.dumps(fields,ensure_ascii=False)},"finish_reason":"stop"}],
                                      "usage":{"prompt_tokens":120,"completion_tokens":31}})
    def state(self,c):
        project=c.get(self.path).raise_for_status().json()
        return dict(rev=project["revision"],sources=list(map(small,project["sources"])),
                    interview=[{k:x.get(k) for k in ("role","text","source_ids")} for x in project["interview"]],
                    mocks=self.calls,documents=[(x["name"],x["version"],x["created_at"]) for x in c.get("/api/v1/workspace").raise_for_status().json()["files"]],
                    notes=[(e["kind"],e["title"],e["revision"]) for e in c.get("/api/v1/library").raise_for_status().json()["entries"]])
    def seed(self,c,root):
        assert not self.seeded and not c.get("/api/v1/prep").raise_for_status().json()["items"]
        self.seeded=True
        def post(path,**data):
            return c.post(path,json=dict(operation_id=str(uuid4()),**data)).raise_for_status().json()
        def upload(kind,name,txt):
            rows=c.post("/api/v1/files",data=dict(kind=kind),files={"file":(name,txt.encode())}).raise_for_status().json()["files"]
            return next(f for f in rows if f["name"]==name)
        post("/api/v1/jobs",company="云帆书屋",title="用户运营实习生",applied_on=None)
        article=md(-1,4350)
        resume=upload("resume","校园实习长简历.md",article+"\n\n## 其他未选经历\n只限原件\n"+md(0,5900))
        p=post("/api/v1/prep",name=INDEX,resume_id=resume["id"],project=article,
               jd="要求会用户访谈、社群活动跟进和数据核对，能区分意愿与已发生的消费行为。",
               supplement="我跟过两场校园试阅，只复核有效问卷，没有独立负责复购统计。")
        self.path="/api/v1/prep/"+p["id"]
        def link(key,text,rev,file=False):
            nonlocal p
            p=post(self.path+"/edit",revision=p["revision"],op="link",library_id=key,library_file=file,library_revision=rev,text=text)
        def bookmark(kind,title,body,excerpt,slug=None):
            key=uuid4().hex
            d=dict(kind=kind,title=title,revision=0,body=body)
            if slug:d.update(url="https://study.invalid/"+slug,keep_body=bool(body))
            c.put("/api/v1/library/"+key,json=d).raise_for_status()
            link(key,excerpt,1)
        for i,title in enumerate(TITLES):
            text=md(i,6750)
            f=upload("material",title+".md",text)
            if i<6:link(f["id"],text,0,True)
            if i==2:
                d=(datetime.now(UTC)-timedelta(days=7)).isoformat(timespec="microseconds")
                with closing(sqlite3.connect((root/"workspace"/"app.sqlite").as_uri()+"?mode=rw",uri=True)) as con:
                    assert con.execute("update material_version set created_at=? where id=?",(d,f["id"])).rowcount==1
                    con.commit()
        upload("material","试阅台现场笔记.md","## 现场笔记校订\n绿松卡分开登记到场和下单。\n只限原件")
        bookmark("note","周例会统计口径","## 周报旧稿\n"+OLD+"\n核查历史记录时使用。",OLD)
        bookmark("web","校报 · 校园阅读节","## 篇首\n另一个校区采用借阅登记表。\n校报记者只抽取了到场读者。",
                 "另一个校区采用借阅登记表。","reader")
        bookmark("web","运营协会 · 年报索引","","","index")
        return self.state(c)
