import { useEffect, useState } from "react";
import { errorMessage, request } from "./api";
import { Drawer } from "./Drawer";
import { Notice } from "./ui";

export function Pairing({ close }: { close: () => void }) {
  const [connected, setConnected] = useState<boolean>();
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  async function load(method = "GET") {
    setWorking(true);
    setError("");
    try {
      const result = await request<{ connected: boolean }>("/bridge", method);
      setConnected(result.connected);
    } catch (e) {
      setError(errorMessage(e, "连接失败，请检查本机服务。"));
    } finally {
      setWorking(false);
    }
  }
  useEffect(() => { void load(); }, []);
  return <Drawer paper title="浏览器插件" subtitle="本机连接" close={close} locked={working}>
    <div className="panel-block">
      <h3>{connected === undefined ? "正在查看连接…" : connected ? "已授权桌宠连接" : "让桌宠读取招聘页"}</h3>
      {connected ? <p>切回招聘页，直接在桌宠选择收藏或填表辅助。</p> : <>
        <p>在 Edge 或 Chrome 的扩展管理中开启开发者模式，加载项目的 <code>extension</code> 文件夹并固定图标。旧版请重新加载至 0.5.1。</p>
        <p>点击工具栏上的 InterviewGo 图标，首次连接时允许访问普通网页。请在 60 秒内核对图标和桌宠上的四位数字。若相同，在桌宠点「一致，连接」。</p>
      </>}
      <p>从桌宠发起操作时才读取当前页。识别岗位和起草网申需分别确认，每次调用模型都可能计费。</p>
      <p>关闭浏览器、重启服务或满 12 小时后需重新连接。断开后桌宠停止读页，网站权限可在扩展管理中撤销。</p>
    </div>
    {error && <Notice error>{error}</Notice>}
    <div className="panel-actions">
      <button disabled={working} onClick={() => load()}>检查连接</button>
      {connected && <button disabled={working} onClick={() => load("DELETE")}>断开连接</button>}
    </div>
  </Drawer>;
}
