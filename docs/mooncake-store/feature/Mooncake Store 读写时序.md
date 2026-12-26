---
title: Mooncake Store 读写时序
slug: mooncake-store-io-sequences
collection: mooncake
category: 特性分析
doc_stage: Research
tags:
  - Mooncake Store
  - KV Cache
  - DFS
  - Layerwise
  - UCM
---

# Mooncake Store 读写时序

原生 Batch、Layerwise 和 DFS 路径以 [Mooncake main · ac733f9d](https://github.com/kvcache-ai/Mooncake/commit/ac733f9dce28150317971f2d8840958513e7346e) 为准。UCM 路径对应 [UCM 外部 KV 缓存方案 · Mooncake PR #6866](https://github.com/kvcache-ai/Mooncake/pull/6866)（草案 `1aec3291`），使用 KVClient 插件。

| 场景 | 批量读 | 批量写 |
| --- | --- | --- |
| 原生 Batch | 向 Master 查副本，按 key 选择数据源 | 按 key 申请空间，传输后提交或撤销 |
| Layerwise · 内存 | 会话缓存副本与租约，按层读取 | 按整个对象申请空间，逐层写完后提交 |
| DFS · POSIX | 支持整对象读和逐层读 | 支持整对象写。逐层写在建会话时返回 `INVALID_PARAMS (-600)` |
| UCM · PR #6866 | 支持整对象和逐层回退读取 | 支持整对象双写、逐层双写和仅外部写入 |

使用 BetterHTMLReader 在阅读视图中切换场景。图中 A、B 是两个示例 key。逐层示例中，每个 key 对应一个 8 KiB 的 KV Block，两层各占 4 KiB，起始偏移分别为 0 和 4096 字节。返回值按输入 key 的顺序排列。

```htmlrender
<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>Mooncake Store 读写时序</title>
<style>
  :root {
    color-scheme:light dark;
    --background:light-dark(#fff,#191919);
    --foreground:light-dark(#191b21,#f0f1f4);
    --viz-series-1:light-dark(#2784ed,#8bc7ff);
    --viz-series-2:light-dark(#ea720c,#ffb571);
    --line:color-mix(in srgb,var(--foreground) 18%,var(--background));
    --control:light-dark(#1875d3,#8bc7ff);
    --selected:light-dark(#fff,#09233e);
    background:var(--background);color:var(--foreground);
    font:14px/1.5 system-ui,"Segoe UI","Microsoft YaHei",sans-serif;
  }
  *{box-sizing:border-box}
  body{margin:0;padding:12px 4px;overflow-wrap:anywhere}
  h2{font-size:19px;line-height:1.35;font-weight:650;margin:0}
  .text-small{font-size:12px}
  .viz-controls{display:flex;flex-wrap:wrap;align-items:center;gap:7px}
  button,select{
    font:inherit;line-height:1.35;color:inherit;background:var(--background);
    border:1px solid var(--line);border-radius:20px;padding:7px 12px;
    min-height:35px;min-width:0;max-width:100%;cursor:pointer;
  }
  button:hover,select:hover{border-color:var(--control)}
  button[aria-pressed="true"]{background:var(--control);border-color:var(--control);color:var(--selected);font-weight:600}
  button:focus-visible,select:focus-visible{outline:2px solid var(--control);outline-offset:2px}
  @media(pointer:coarse){button,select{min-height:44px}}
</style>
</head>
<body>
<div id="moon-sequences" lang="zh-CN">
  <header class="nr-head">
    <h2>调用链与数据流</h2>
    <span class="text-small" data-revision></span>
  </header>
  <div class="viz-controls nr-tabs" role="group" aria-label="存储场景">
    <button type="button" data-group="batch" aria-pressed="true">原生 Batch</button>
    <button type="button" data-group="layer" aria-pressed="false">Layerwise</button>
    <button type="button" data-group="dfs" aria-pressed="false">DFS</button>
    <button type="button" data-group="ucm" aria-pressed="false">UCM · 草案</button>
  </div>
  <div class="viz-controls nr-actions" role="group" aria-label="读写方式"></div>
  <div class="nr-toolbar">
    <label class="nr-choose"><span>场景</span><select class="form-select" aria-label="时序场景"></select></label>
    <div class="viz-controls" data-switch role="group" aria-label="读取视角">
      <button type="button" data-mode="0" aria-pressed="true">客户端调用</button>
      <button type="button" data-mode="1" aria-pressed="false">后端细节</button>
    </div>
    <span class="text-small" data-config></span>
  </div>
  <div class="nr-legend text-small">
    <span><i></i>调用 / RPC</span>
    <span><i class="reply"></i>返回结果</span>
    <span class="nr-bytes"><i class="bytes"></i>KV 数据</span>
    <span class="nr-task" hidden><i></i>已提交，等待收取结果</span>
  </div>
  <div class="nr-graphic">
    <svg xmlns="http://www.w3.org/2000/svg" role="img" aria-label="时序图"></svg>
  </div>
  <div class="nr-detail" aria-live="polite">
    <span class="text-small" data-topic></span>
    <span data-value></span>
  </div>
</div>
<style>
  #moon-sequences {
    --ctrl:color-mix(in srgb,var(--viz-series-1) 84%,var(--foreground));
    --flow:color-mix(in srgb,var(--viz-series-2) 83%,var(--foreground));
    --soft:color-mix(in srgb,var(--foreground) 5%,var(--background));
    --faint:color-mix(in srgb,var(--foreground) 24%,var(--background));
    --sub:color-mix(in srgb,var(--foreground) 78%,var(--background));
    --tint:color-mix(in srgb,var(--viz-series-1) 8%,var(--background));
    max-width:990px;margin:0 auto;font-variant-numeric:tabular-nums;
  }
  #moon-sequences [hidden] {display:none!important}
  #moon-sequences .nr-head, #moon-sequences .nr-toolbar, #moon-sequences .nr-choose,
  #moon-sequences .nr-legend, #moon-sequences .nr-legend>span, #moon-sequences .nr-detail {
    display:flex;align-items:center;flex-wrap:wrap;gap:8px 14px;
  }
  #moon-sequences .nr-head {align-items:baseline;margin:0 0 15px;justify-content:space-between}
  #moon-sequences .nr-head span,#moon-sequences [data-config],#moon-sequences [data-topic] {color:var(--sub)}
  #moon-sequences .nr-actions {margin-top:10px;border-top:1px solid var(--line);padding-top:10px}
  #moon-sequences .nr-actions button {border-radius:8px;min-height:32px;padding:5px 11px}
  #moon-sequences .nr-actions button[aria-pressed="true"] {background:var(--tint);border-color:var(--ctrl);color:var(--foreground)}
  #moon-sequences .nr-toolbar {margin:10px 0}
  #moon-sequences .nr-legend .nr-task i {width:6px;height:14px;border:0;border-radius:2px;background:color-mix(in srgb,var(--ctrl) 44%,var(--background))}
  @media(pointer:coarse){#moon-sequences .nr-actions button{min-height:44px}}
  #moon-sequences .nr-choose {flex-wrap:nowrap;max-width:100%;gap:10px}
  #moon-sequences .nr-choose>span {white-space:nowrap}
  #moon-sequences .nr-legend {gap:6px 20px;color:var(--sub);margin:12px 0}
  #moon-sequences .nr-legend>span {gap:6px;flex-wrap:nowrap}
  #moon-sequences .nr-legend i {width:20px;border-top:2px solid var(--ctrl)}
  #moon-sequences .nr-legend .reply {border-top:1.5px dashed var(--ctrl)}
  #moon-sequences .nr-legend .bytes {border-top:3px solid var(--flow)}
  #moon-sequences .nr-graphic svg {display:block;width:100%}
  #moon-sequences .nr-detail {margin-top:5px;align-items:baseline;padding:10px 13px;line-height:1.55;background:var(--tint);border-radius:8px;overflow-wrap:anywhere}
  #moon-sequences [data-topic] {font-weight:500}
  #moon-sequences [data-value] {flex:1 1 275px}
  @media(max-width:540px){
    #moon-sequences .nr-head {gap:5px}
    #moon-sequences .nr-legend {column-gap:12px}
    #moon-sequences .nr-choose {flex-wrap:wrap;gap:4px 10px}
  }
</style>
<script>
(() => {
  const root=document.getElementById('moon-sequences');
  const picker=root.querySelector('select');
  const svg=root.querySelector('.nr-graphic svg');
  const holder=root.querySelector('.nr-graphic');
  const meter=document.createElement('canvas').getContext('2d');
  const ns='http://www.w3.org/2000/svg';
  const catalog={
    batch:{
      read:['批量读',{pair:'A、B 均命中远端内存',split:'多缓冲区 · 每个 key 两个目标',mixed:'A 命中，B 无记录',mem:'MEMORY · 远端内存',bucket:'LOCAL_DISK · Bucket',file:'LOCAL_DISK · FilePerKey',disk:'DISK · 独立文件',miss:'Master 未找到可读副本'}],
      write:['批量写',{pair:'A、B 各写一个内存副本',split:'多缓冲区 · 每个 key 两个源',partial:'A 成功，B 传输失败'}]
    },
    layer:{
      rLayer:['逐层批量读',{memory:'两层读取 · 复用同一会话',expired:'传输完成时租约已过期'}],
      wLayer:['逐层批量写',{memory:'两层写完后发布',cancel:'调用方中止写入并撤销'}]
    },
    dfs:{
      read:['批量读',{dfs:'POSIX · 共享分片文件',deviceRead:'设备目标 · 先读入主机暂存区'}],
      write:['批量写',{dual:'内存 + DFS · 写入成功',only:'仅写 DFS',device:'GPU / NPU 缓冲区 · 双副本',partial:'A 成功，B 写 DFS 失败',memfail:'内存传输失败',full:'DFS 空间分配失败'}],
      rLayer:['逐层读',{range:'按层读取共享文件',sparse:'同一层 · 两个不相邻的区间'}],
      wLayer:['逐层写',{layer:'不支持 · 建会话时拒绝'}],
      io:['D2H 与 I/O',{npu:'NPU 源地址 · 逐片 D2H',host:'主机源地址 · 复用原始切片',iov:'同一 key · 多个 Slice',batch:'同一批次 · 多个 key'}]
    },
    ucm:{
      read:['批量读',{mixed:'A 原生命中，B 无记录',unready:'A 原生命中，B 副本未就绪',native:'两项均命中原生内存',failed:'原生传输失败'}],
      write:['批量写',{dual:'A、B 双写成功',fallback:'B 仅外部写成功',native:'B 仅原生写成功',fail:'B 两路均失败'}],
      rLayer:['逐层读',{mixed:'A 读原生，B 读 UCM',external:'两项均从 UCM 分段读取'}],
      wLayer:['逐层写',{dual:'A、B 逐层双写',fallback:'A 双写，B 仅写 UCM',broken:'B 原生分段写失败，撤销该副本'}]
    }
  };
  const state={group:'batch',view:0,action:{batch:'read',layer:'rLayer',dfs:'read',ucm:'read'},selection:{}};
  const tabButtons=Array.from(root.querySelectorAll('[data-group]'));
  const modeButtons=Array.from(root.querySelectorAll('[data-mode]'));
  const actions=root.querySelector('.nr-actions');
  const config=root.querySelector('[data-config]');
  const current=()=>state.action[state.group];
  function sync(){
    const group=state.group, op=current(), scope=group+'-'+op;
    const choices=catalog[group][op][1];
    const key=state.selection[scope]??Object.keys(choices)[0];
    tabButtons.forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.group===group)));
    root.querySelector('[data-revision]').textContent=group==='ucm'
      ?'PR #6866 · 1aec3291　/　KVClient · dd7b225c'
      :'Mooncake main · ac733f9d';
    if(actions.dataset.scope!==group){
      actions.replaceChildren(...Object.entries(catalog[group]).map(([id,[label]])=>{
        const button=document.createElement('button');
        button.type='button';
        button.dataset.action=id;
        button.textContent=label;
        button.addEventListener('click',()=>{state.action[group]=id;sync()});
        return button;
      }));
      actions.dataset.scope=group;
    }
    for(const b of actions.children)b.setAttribute('aria-pressed',String(b.dataset.action===op));
    if(picker.dataset.scope!==scope){
      picker.replaceChildren(...Object.entries(choices).map(([id,name])=>new Option(name,id)));
      picker.dataset.scope=scope;
    }
    picker.value=key;
    picker.disabled=picker.options.length===1;
    const hasView=op==='read'&&['mem','file','bucket','disk','miss','dfs'].includes(key);
    root.querySelector('[data-switch]').hidden=!hasView;
    modeButtons.forEach((b,i)=>b.setAttribute('aria-pressed',String(state.view===i)));
    config.hidden=hasView;
    config.textContent=op==='io'?'batch_put_from · POSIX DFS':
      op==='rLayer'||op==='wLayer'?'每个 Block 两层 · 每层 4 KiB':
      group==='ucm'?'KVClient 插件已启用':group==='batch'?'远端内存 · 每个 key 8 KiB':'';
    draw();
  }
  tabButtons.forEach(b=>b.addEventListener('click',()=>{state.group=b.dataset.group;sync()}));
  modeButtons.forEach((b,i)=>b.addEventListener('click',()=>{state.view=i;sync()}));
  picker.addEventListener('change',()=>{state.selection[state.group+'-'+current()]=picker.value;sync()});
  function model(){
    const group=state.group, op=current(), key=picker.value;
    if(group==='ucm')return ucmPlan(op,key);
    if(op==='io')return bufferPlan(key);
    if(op==='wLayer'&&group==='dfs')return dfsWrite('layer');
    if(op==='rLayer'||op==='wLayer')return layerPlan(group,op,key);
    if(op==='write')return group==='dfs'?dfsWrite(key):batchPlan(op,key);
    if(key==='deviceRead'||['pair','mixed','split'].includes(key))return batchPlan(op,key);
    return state.view===0?clientRead(key):backendRead(key);
  }
  const clientLanes=[
    ['上层应用','Python','应用'],
    ['RealClient','real_client.cpp','封装层'],
    ['Client','client_service.cpp','Client'],
    ['Master','MasterService','Master']
  ];
  // Each operation is represented by the caller, callee and message in execution order.
  function sequence(...targets){
    const lanes=clientLanes.concat(targets), rows=[];
    const section=(caption,extra)=>rows.push({caption,extra});
    const call=(a,b,txt,kind='call')=>rows.push({a,b,txt,kind});
    const local=(a,txt)=>call(a,a,txt);
    const reply=(a,b,txt)=>call(a,b,txt,'reply');
    const bytes=(a,b,txt)=>call(a,b,txt,'data');
    const done=(topic,value)=>({lanes,rows,topic,value});
    return {section,call,local,reply,bytes,done};
  }
  const memoryLane=['内存副本','远端内存','内存'];
  const dfsLanes=[['DFS 后端','请求端进程','后端'],['共享文件','POSIX','文件']];
  function batchPlan(op,key){
    const device=key==='deviceRead', split=key==='split';
    const {section,call,local,reply,bytes,done}=sequence(...(device?dfsLanes:[memoryLane]));
    if(op==='write'){
      const fail=key==='partial';
      section('01　分配内存副本','两个新 key · 每个 8192 字节');
      call(0,1,split?'batch_put_from_multi_buffers([A, B], …)':'batch_put_from([A, B], ptrs, sizes, config)');
      local(1,split?'每个 key 两个源 Slice，各 4096 字节':'把源地址和长度整理为 Slice');
      call(1,2,'Client::BatchPut · A、B 的源切片');
      call(2,3,'MasterClient::BatchPutStart');
      local(3,'为 A、B 分配空间 · PROCESSING');
      reply(3,2,'两个副本描述符，含地址与传输端点');
      section('02　写入数据','Client 提交传输并等待');
      bytes(2,4,'SubmitTransfers → Transfer Engine WRITE');
      reply(4,2,fail?'A 完成，B 返回 TRANSFER_FAIL':'A、B 完成');
      local(2,'WaitForTransfers → FinalizeBatchPut');
      section('03　按 key 提交',fail?'仅发布 A':'发布 A、B');
      call(2,3,fail?'BatchPutEnd([A], ALL)':'BatchPutEnd([A, B], ALL)');
      local(3,'PutEnd · PROCESSING → COMPLETE');
      reply(3,2,'提交成功');
      if(fail){
        call(2,3,'BatchPutRevoke([B], ALL)');
        reply(3,2,'撤销 B 的预留');
      }
      reply(2,1,'CollectResults · 还原输入顺序');
      reply(1,0,fail?'[0, -800]':'[0, 0]');
      return done('对象可见性',fail?'本例 B 的传输失败，A 可立即读取。批次中的两个 key 分别提交和撤销。':'每个 key 在 Master 完成 PutEnd 后可读。一次 BatchPut 提交整对象，多块源缓冲区也共用一次提交。');
    }
    const partial=key==='mixed';
    section('01　定位数据源','A、B 各有一个目标对象');
    call(0,1,split?'batch_get_into_multi_buffers([A, B], …)':'batch_get_into([A, B], ptrs, sizes)');
    call(1,2,'Client::BatchQuery([A, B])');
    call(2,3,'MasterClient::BatchGetReplicaList');
    local(3,'逐 key 查询可读副本并授予读租约');
    reply(3,2,partial?'A 命中，B 返回 OBJECT_NOT_FOUND':device?'DFS 文件位置、长度与租约':'内存端点、地址、长度与租约');
    reply(2,1,'逐 key 返回 QueryResult 或错误');
    section('02　按副本读取',device?'目标为 GPU / NPU 缓冲区':'使用已有查询结果');
    local(1,device?'选中 DFS，为每个 key 分配主机暂存区':partial?'记录 B 的错误，只为 A 创建目标切片':split?'每个 key 两个目标缓冲区，各 4096 字节':'SelectBestReplica · 目标地址转为 Slice');
    call(1,2,partial?'BatchGet([A], query, slices)':'BatchGet([A, B], queries, slices)');
    if(device){
      call(2,4,'DistributedStorageBackend::BatchRead');
      call(4,5,'PosixFsAdapter::ReadAt → preadv');
      bytes(5,2,'A、B → 请求端主机暂存区');
      reply(4,2,'返回每个 key 的读取状态');
    }else{
      call(2,4,'TransferSubmitter → Transfer Engine READ');
      bytes(4,2,partial?'A → 目标缓冲区':'A、B → 各自的目标切片');
    }
    section('03　返回结果','成功项返回字节数');
    local(2,'校验租约和可选的对象校验和');
    reply(2,1,'返回传输状态');
    if(device)local(1,'H2D · 暂存区数据复制到设备目标地址');
    reply(1,0,partial?'[8192, -704]':'[8192, 8192]');
    return done('本批结果',device?'普通 DFS 整对象读在目标为设备地址时先使用主机暂存区，传输完成后拷贝到设备。':partial?'未命中的 B 保留 Master 查询错误，A 仍正常读取。':'数据写入调用方提供的目标地址。返回值是每个 key 的总字节数，同一 key 的多个目标切片合并计数。');
  }
  function layerPlan(group,op,key){
    const dfs=group==='dfs', expired=key==='expired', cancel=key==='cancel', sparse=key==='sparse';
    const {section,call,local,reply,bytes,done}=sequence(...(dfs?dfsLanes:[memoryLane]));
    if(op==='wLayer'){
      section('01　建立写会话','A、B 各预留 8192 字节');
      call(0,1,'batch_put_session_start([A, B], sizes, config)');
      call(1,2,'StartBatchPutForSizes');
      call(2,3,'BatchPutStart · 按完整 Block 大小申请');
      reply(3,2,'A、B 内存副本均为 PROCESSING');
      reply(2,1,'返回描述符，保存至 put_sessions_');
      reply(1,0,'[0, 0] · 写会话已建立');
      section('02　按层写入',cancel?'只写第 0 层，随后取消':'循环 2 次 · 目标偏移依次为 0、4096');
      call(0,1,'batch_put_from_multi_buffer_ranges');
      local(1,'查写会话，校验每段目标范围');
      call(1,2,'BatchTransferWriteRanges · A、B');
      bytes(2,4,'WRITE · 各副本基址 + 对象内偏移');
      reply(4,2,'本层两个 key 均写入完成');
      reply(2,1,'按 key 统计本层写入字节数');
      reply(1,0,'本层返回 [4096, 4096]');
      section('03　'+(cancel?'撤销会话':'提交会话'),cancel?'不发布未写完的对象':'最后一层成功后提交');
      call(0,1,cancel?'batch_put_session_revoke([A, B])':'batch_put_session_end([A, B])');
      local(1,'停止接收新分段，等待在途传输');
      call(1,2,cancel?'Client::BatchPutRevoke':'Client::BatchPutEnd');
      call(2,3,cancel?'BatchPutRevoke([A, B], ALL)':'BatchPutEnd([A, B], MEMORY)');
      reply(3,2,cancel?'释放预留，A、B 均未发布':'A、B 标记 COMPLETE');
      reply(2,1,'清理本地写会话');
      reply(1,0,cancel?'撤销返回 [0, 0]':'提交返回 [0, 0]');
      return done('会话边界',cancel?'示例由调用方主动撤销。单次分段写入成功只说明该段传输完成。':'同一批 Block 跨层复用写会话。调用方确认所有层成功后调用 end，分段失败或中断时应调用 revoke。');
    }
    section('01　固定读取来源',dfs?'A、B 已有完整 DFS 副本':'A、B 均有完整内存副本');
    call(0,1,'batch_get_session_start([A, B])');
    call(1,2,'Client::BatchQuery([A, B])');
    call(2,3,'BatchGetReplicaList · 查询一次');
    reply(3,2,dfs?'共享文件路径、基准偏移、大小和租约':'可读内存副本与租约');
    reply(2,1,'返回各 key 的 QueryResult');
    local(1,dfs?'选中 DFS，缓存描述符和租约':'选中 MEMORY，缓存描述符和租约');
    reply(1,0,'[0, 0] · 读会话已建立');
    section('02　按层读取',sparse?'示例取第 1 层首尾两个区间':expired?'示例取第 1 层，偏移 4096':'循环 2 次 · 源偏移依次为 0、4096');
    call(0,1,'batch_get_into_multi_buffer_ranges');
    local(1,'查 get_sessions_，检查租约和区间');
    if(dfs){
      local(1,sparse?'每个 key 合并为 [4096, 8192) 窗口':'按 key 计算窗口，分配主机暂存区');
      call(1,2,'Client::BatchReadFileReplicaRanges');
      call(2,4,'BatchRead · 描述符 + 窗口偏移和长度');
      call(4,5,'preadv · 文件基准偏移 + 窗口偏移');
      bytes(5,1,'每个 key 读 4096 字节到主机暂存区');
      reply(4,2,'返回窗口读取状态');
      reply(2,1,'返回各 key 的结果');
      local(1,'分发到目标缓冲区，拷贝前后复查租约');
    }else{
      call(1,2,'Client::BatchTransferReadRanges');
      call(2,4,'READ · 远端基址 + 对象内偏移');
      bytes(4,2,'写入 A、B 这一层的目标切片');
      reply(2,1,'返回传输字节数');
      local(1,expired?'复查时租约已过期，移除 A、B 会话':'传输完成后复查租约');
    }
    reply(1,0,expired?'[-707, -707] · 丢弃本层结果':sparse?'每个 key 的有效字节数 [2048, 2048]':'每层 [4096, 4096]');
    section('03　结束读会话','本地释放，不向 Master 提交');
    call(0,1,'batch_get_session_end([A, B])');
    reply(1,0,'清理 get_sessions_，返回 0');
    return done(dfs?'DFS 读窗口':'租约',sparse?'每个 key 只请求 [4096, 5120) 和 [7168, 8192)。DFS 读取覆盖两段的 4096 字节窗口，再分发所需的 2048 字节。':dfs?'示例中没有可选的完整内存副本。DFS 按本层所需的字节窗口读入主机暂存区，再分发到调用方目标。':expired?'本例两个 key 在同一批获得相同期限的租约。传输结束时均已过期，返回 LEASE_EXPIRED，下一次读取需重建会话。':'逐层读取复用同一次 Master 查询。RealClient 在传输前后检查租约，每层返回各 key 实际读取的字节数。');
  }
  function ucmPlan(op,key){
    const {section,call,local,reply,bytes,done}=sequence(
      memoryLane,['UCM 插件','C ABI','插件'],['KVClient','外部 KV','外部 KV']);
    const layered=op==='rLayer'||op==='wLayer';
    const write=op==='write'||op==='wLayer';
    const onlyExternal=key==='external', split=key==='fallback', broken=key==='broken';
    function submit(who,callback,method,keys,ranges){
      call(who,5,callback+'('+keys+')');
      local(5,ranges?'校验已注册地址 · 映射 KVBuffer.offset':'把已注册的切片映射为 KVBuffer');
      call(5,6,method+' · '+keys,'submit');
      reply(6,5,'返回异步任务 ID');
      reply(5,who,'返回任务句柄');
      if(write)bytes(2,6,'异步数据流 · 注册的源缓冲区 → UCM');
    }
    function wait(who,result){
      call(who,5,'等待已提交的外部任务');
      call(5,6,'KvClient::Wait(task)','wait');
      if(!write)bytes(6,1,'外部数据已写入注册的目标区');
      reply(6,5,'逐项返回任务状态');
      reply(5,who,result);
    }
    if(!write){
      const hit=key==='native', fail=key==='failed';
      const externalKeys=onlyExternal?'A、B':'B';
      section('01　按 key 选源',layered?'在 start 阶段确定读取来源':'先查 Master，优先使用就绪副本');
      call(0,1,layered?'batch_get_session_start([A, B])':'batch_get_into([A, B], ptrs, sizes)');
      call(1,2,'Client::BatchQuery([A, B])');
      call(2,3,'BatchGetReplicaList');
      reply(3,2,hit||fail?'A、B 的原生内存副本均已就绪':onlyExternal?'A、B 均为 OBJECT_NOT_FOUND':key==='unready'?'A 就绪 · B 为 REPLICA_IS_NOT_READY':'A 就绪 · B 为 OBJECT_NOT_FOUND');
      reply(2,1,'返回原生查询结果');
      if(hit||fail){
        section('02　读取内存','没有需要回退的查询项');
        call(1,2,'BatchGet([A, B], queries, slices)');
        call(2,4,'Transfer Engine READ');
        bytes(4,2,fail?'A 读取成功，B 传输失败':'A、B 数据写入目标地址');
        reply(2,1,fail?'B 返回 TRANSFER_FAIL':'A、B 均成功');
        reply(1,0,fail?'[8192, -800]':'[8192, 8192]');
        return done('回退条件',fail?'原生副本定位成功后的传输失败会直接返回错误。B 不会再向 UCM 发起读取。':'只有原生查询返回 OBJECT_NOT_FOUND 或 REPLICA_IS_NOT_READY，客户端才把相应 key 交给外部后端。');
      }
      if(layered){
        call(1,2,'BatchQueryExternal · '+externalKeys);
        call(2,5,'exists_async · '+externalKeys);
        call(5,6,'QueryAsync → Wait');
        reply(6,5,'外部命中');
        reply(5,2,'返回存在性结果');
        reply(2,1,'缓存 ExternalReadSource · '+externalKeys);
        reply(1,0,'会话就绪 [0, 0]');
      }
      section('02　'+(layered?'逐层读取':'批量读取'),layered?'循环 2 次 · 源偏移 0、4096':'只向外部请求 B');
      if(layered)call(0,1,'batch_get_into_multi_buffer_ranges');
      call(1,2,layered?'BatchGetExternalRangesAsync':'BatchGetExternalAsync');
      submit(2,layered?'get_ranges_async':'get_async','LoadAsync',externalKeys,layered);
      reply(2,1,'返回外部任务，暂不等待');
      if(!onlyExternal){
        call(1,2,layered?'BatchTransferReadRanges(A)':'BatchGet(A, query, slices)');
        call(2,4,'Transfer Engine READ · A');
        bytes(4,2,'A → 已注册的目标地址');
        reply(2,1,layered?'A 本层租约有效，返回 4096':'A 读取成功');
      }
      wait(1,'返回 '+externalKeys+' 的读取字节数');
      reply(1,0,layered?'每层按 A、B 返回 [4096, 4096]':'按 A、B 返回 [8192, 8192]');
      if(layered){
        section('03　结束会话','释放读取来源记录');
        call(0,1,'batch_get_session_end([A, B])');
        reply(1,0,'清理本地会话，返回 0');
      }
      return done('读取来源',layered?'外部 key 在建会话时先查存在性，后续每层按对象偏移读取。原生 key 使用缓存的副本和租约。':'示例中 B 在 UCM 命中。客户端先提交 B 的异步读，再读原生 A，最后等待 B 并按输入顺序合并结果。');
    }
    if(layered){
      section('01　建立写会话','预留原生空间，按 key 记录可写路径');
      call(0,1,'batch_put_session_start([A, B], sizes, config)');
      call(1,2,'StartBatchPutForSizes');
      call(2,3,'BatchPutStart · 每个 Block 8192 字节');
      reply(3,2,split?'A 获得副本，B 无可用空间':'A、B 内存副本均为 PROCESSING');
      reply(2,1,split?'B 无待撤销的预留，标记 external_only':'缓存 A、B 的原生描述符');
      reply(1,0,'会话就绪 [0, 0]');
      section('02　逐层写入',broken?'第 0 层成功，第 1 层 B 原生失败':'循环 2 次 · 目标偏移 0、4096');
      call(0,1,'batch_put_from_multi_buffer_ranges');
      call(1,2,'BatchPutExternalRangesAsync');
      submit(2,'put_ranges_async','StoreAsync','A、B',true);
      reply(2,1,'返回任务，继续写原生副本');
      call(1,2,split?'BatchTransferWriteRanges(A)':'BatchTransferWriteRanges(A, B)');
      bytes(2,4,split?'A 按层偏移写入':'A、B 按层偏移写入');
      reply(4,2,broken?'第 1 层 B 的原生传输失败':'原生传输完成');
      reply(2,1,'返回原生分段结果');
      wait(1,'A、B 外部分段写成功');
      local(1,'按 key 和写入目标记录失败状态');
      reply(1,0,'两层均返回 [4096, 4096]');
      section('03　结束会话',split?'只提交 A 的原生副本':broken?'撤销不完整的原生 B':'提交完整的原生副本');
      call(0,1,'batch_put_session_end([A, B])');
      local(1,'封闭会话，等待在途传输完成');
      if(broken){
        call(1,2,'撤销 B 的原生预留');
        call(2,3,'BatchPutRevoke([B], ALL)');
        reply(3,2,'B 已撤销');
        reply(2,1,'B 的外部各段均成功');
      }
      if(split)local(1,'关闭 B 的 external_only 会话');
      call(1,2,'Client::BatchPutEnd');
      call(2,3,split||broken?'BatchPutEnd([A], MEMORY)':'BatchPutEnd([A, B], MEMORY)');
      reply(3,2,'提交的原生副本变为 COMPLETE');
      reply(2,1,'原生提交成功');
      reply(1,0,'结束会话 [0, 0]');
      return done('分段结果',broken?'B 的原生副本不完整，撤销成功后由全程成功的外部路径满足写入。分段不能跨两路拼成一个成功对象。':split?'B 建会话时未取得原生空间，后续只向外部写。UCM 通过每层的 StoreAsync 和 Wait 完成写入。':'每层都等本层的外部任务完成。end 处理原生提交和本地会话清理，插件接口没有额外的外部 PutEnd。');
    }
    const allocFail=split||key==='fail', extFail=key==='native'||key==='fail';
    section('01　异步提交外部写','新 key A、B · 原生各请求一份内存');
    call(0,1,'batch_put_from([A, B], ptrs, sizes, config)');
    call(1,2,'Client::BatchPut');
    submit(2,'put_async','StoreAsync','A、B',false);
    section('02　执行原生写','外部任务可与原生操作重叠');
    call(2,3,'BatchPutStart([A, B])');
    reply(3,2,allocFail?'A 获得内存，B 为 NO_AVAILABLE_HANDLE':'A、B 获得原生副本地址');
    bytes(2,4,allocFail?'Transfer Engine WRITE · A':'Transfer Engine WRITE · A、B');
    reply(4,2,'WaitForTransfers · 已分配的副本写成功');
    call(2,3,allocFail?'BatchPutEnd([A], ALL)':'BatchPutEnd([A, B], ALL)');
    reply(3,2,'原生提交成功');
    section('03　汇总两路结果','按 key 判断整对象写入是否成功');
    wait(2,extFail?'A 成功，B 外部写入失败':'A、B 外部写入成功');
    local(2,'CompleteExternalPut · 逐 key 合并');
    reply(2,1,key==='fail'?'A 成功，B 保留原生分配错误':'两个 key 均有一路成功');
    reply(1,0,key==='fail'?'[0, -200]':'[0, 0]');
    return done('整对象写入',key==='fail'?'B 两路都失败，返回原生错误 NO_AVAILABLE_HANDLE。A 独立成功。':split?'B 只在 UCM 写成功，Master 中没有 B 的原生记录。':extFail?'B 的外部写失败，原生提交已成功，因此 B 仍返回 0。':'先提交外部，再执行原生写。一次写入可由任一路成功满足，返回前仍须等待已提交的外部任务。');
  }
  function clientRead(key) {
    const lanes=clientLanes.slice(), rows=[];
    const topic='client_service.cpp';
    let value;
    const group=(caption,extra)=>rows.push({caption,extra});
    const msg=(a,b,txt,kind='call')=>rows.push({a,b,txt,kind});
    const local=(a,txt)=>msg(a,a,txt);
    const back=(a,b,txt)=>msg(a,b,txt,'reply');
    const data=(a,b,txt)=>msg(a,b,txt,'data');
    const ssd=key==='bucket'||key==='file';
    const miss=key==='miss';
    group('01　查询副本','RealClient 与 Client 在同一进程');
    msg(0,1,'batch_get_into(keys, ptrs, sizes)');
    msg(1,2,'client_->BatchQuery(keys)');
    msg(2,3,'RPC · MasterClient::BatchGetReplicaList');
    if(miss){
      local(3,'逐 key 检查元数据与副本可读状态');
      back(3,2,'OBJECT_NOT_FOUND 或 REPLICA_IS_NOT_READY');
      back(2,1,'保留每个 key 的查询错误');
      back(1,0,'返回对应的负错误码');
      value='BatchQuery（1667 行）返回查询错误。这些 key 跳过数据读取。';
    }else{
      local(3,'筛选可读副本，授予读租约');
      back(3,2,'副本描述符、租约 TTL、可选校验和');
      back(2,1,'逐 key 返回 QueryResult');
      if(ssd){
        const bucket=key==='bucket';
        lanes.push(['SSD 持有端','FileStorage','持有端']);
        group('02　跨进程读盘','RealClient 直接请求持有端');
        local(1,'选中 LOCAL_DISK，按 RPC 地址分组');
        msg(1,4,'ClientRequester RPC · batch_get_offload_object');
        local(4,'FileStorage::BatchGet → LoadBatch');
        local(4,'FileStorage::BatchLoad');
        if(bucket){
          local(4,'BucketStorageBackend → ReadBucketValues');
        }else{
          local(4,'StorageBackendAdaptor → LoadObject');
        }
        back(4,1,'batch_id、暂存地址、传输端点、GC TTL');
        group('03　拉取数据','Client 提交传输，RealClient 释放暂存区');
        msg(1,2,'client_->BatchGetOffloadObject');
        msg(2,4,'TransferSubmitter → Transfer Engine READ');
        data(4,2,'远端暂存区 → 请求端指定缓冲区');
        back(2,1,'返回传输结果');
        msg(1,4,'RPC · release_offload_buffer(batch_id)');
        msg(1,2,'client_->VerifyObjectChecksum');
        back(2,1,'校验通过或未启用校验');
        value='BatchQuery（1667 行）→ BatchGetOffloadObject（5076 行）→ VerifyObjectChecksum（1804 行）。读盘由持有端完成。';
      }else{
        if(key==='dfs')lanes.push(['DFS 后端','请求端进程','DFS 后端']);
        if(key==='disk')lanes.push(['文件读取','请求端线程池','读线程']);
        if(key==='mem')lanes.push(['内存持有端','远端内存','内存端']);
        const kind={dfs:'DFS',disk:'DISK',mem:'MEMORY'}[key];
        group('02　选择 '+kind,'复用查询结果，无需再次查询 Master');
        local(1,'SelectBestReplica · 准备目标切片');
        msg(1,2,'client_->BatchGet(keys, query_results, slices)');
        if(key==='dfs'){
          local(2,'按 key 组装 DfsReadRequest');
          msg(2,4,'dfs_storage_backend_->BatchRead');
          local(4,'PosixFsAdapter::ReadAt → preadv');
          data(4,2,'共享文件 → 目标或暂存缓冲区');
          value='BatchQuery（1667 行）→ BatchGet（2014 行）→ 调用 DFS 后端的 BatchRead（2222 行）。';
        }else if(key==='disk'){
          msg(2,4,'TransferSubmitter → submitFileReadOperation');
          local(4,'FilereadWorkerPool → StorageBackend::LoadObject');
          data(4,2,'文件数据 → 请求端主机暂存区');
          value='BatchQuery（1667 行）→ BatchGet（2014 行）→ 提交文件读取任务（2167 行）。';
        }else{
          msg(2,4,'TransferSubmitter → Transfer Engine READ');
          data(4,2,'远端内存 → 目标缓冲区');
          value='BatchQuery（1667 行）→ BatchGet（2014 行）→ TransferSubmitter。图示为远端内存读取，本地热缓存未命中。';
        }
        local(2,'检查读租约和可选校验和');
        back(2,1,'逐 key 返回读取状态');
        if(key!=='mem')local(1,'使用暂存区时，拷贝到上层目标地址');
      }
      back(1,0,'按输入顺序返回字节数或错误码');
    }
    return {lanes,rows,topic,value};
  }
  const backendLanes=[
    ['上层应用','Python','应用'],
    ['请求端','RealClient / Client','读端'],
    ['Master','副本与租约','Master']
  ];
  function backendRead(key) {
    const lanes=backendLanes.slice(), rows=[];
    let topic='副本登记', value='';
    const group=(caption,extra)=>rows.push({caption,extra});
    const msg=(a,b,txt,kind='call')=>rows.push({a,b,txt,kind});
    const local=(a,txt)=>msg(a,a,txt);
    const back=(a,b,txt)=>msg(a,b,txt,'reply');
    const data=(a,b,txt)=>msg(a,b,txt,'data');
    const ssd=key==='bucket'||key==='file';
    const miss=key==='miss';
    group('01　查询副本','整批 keys 共用一次查询');
    msg(0,1,'batch_get_into(keys, ptrs, sizes)');
    local(1,'batch_get_into_internal → BatchQuery');
    msg(1,2,'BatchGetReplicaList(keys, tenant)');
    if(miss) {
      local(2,'按租户和 key 查询，筛选可读副本');
      local(2,'A 无记录 · OBJECT_NOT_FOUND');
      local(2,'B 未就绪 · REPLICA_IS_NOT_READY');
      back(2,1,'批量返回 A、B 各自的查询错误');
      group('02　保留逐项错误','A、B 均跳过数据读取');
      back(1,0,'按原顺序返回两个负错误码');
      topic='原生查询边界';
      value='本次读取只使用 Master 返回的副本。未命中的 key 不会触发后端扫盘或按 key 试读。';
    } else {
      local(2,'逐 key 筛选可读副本，授予读租约');
      back(2,1,'副本列表、租约 TTL、可选校验和');
      if(ssd) {
        const bucket=key==='bucket';
        lanes.push(['SSD 持有端','FileStorage','持有端'],[bucket?'Bucket':'FilePerKey',bucket?'按桶读取':'每键一文件','后端']);
        group('02　选择 LOCAL_DISK','跨进程 · 按持有端地址分组');
        local(1,'SelectBestReplica → 按 transport_endpoint 分组');
        msg(1,3,'RPC · batch_get_offload_object(keys, sizes)');
        local(3,'FileStorage::BatchGet → LoadBatch');
        local(3,'FileStorage::BatchLoad · 按 key 传入 Slice');
        msg(3,4,bucket?'BucketStorageBackend::BatchLoad':'StorageBackendAdaptor::BatchLoad');
        if(bucket) {
          local(4,'BatchLoadWithStaging → ReadBucketValues');
          data(4,3,'数据写入持有端的暂存区');
          value='SSD 持有端卸载成功后，调用 NotifyOffloadSuccess 向 Master 登记地址和大小。持有端按桶号和偏移读盘。io_uring 合并读可直接调用 BatchLoadWithStaging。';
        } else {
          local(4,'逐 key 解析文件路径');
          local(4,'StorageBackend::LoadObject → 解码 KVEntry');
          data(4,3,'拷贝 value 到持有端的暂存区');
          value='FilePerKey 和 Bucket 都登记为 LOCAL_DISK。具体文件路径由持有端按 key 计算，Master 返回持有端 RPC 地址。';
        }
        back(3,1,'batch_id、暂存地址、传输端点、GC TTL');
        group('03　取回数据','由请求端发起 Transfer Engine READ');
        msg(1,3,'BatchGetOffloadObject · 按地址发起读');
        data(3,1,'暂存区 → 上层指定的目标缓冲区');
        msg(1,3,'RPC · release_offload_buffer(batch_id)');
        local(1,'检查读租约和可选校验和');
      } else if(key==='dfs') {
        lanes.push(['DFS 后端','请求端进程','DFS 后端'],['共享文件','POSIX','共享文件']);
        group('02　选择 DFS','读取位置来自 Master 的 DFS 描述符');
        local(1,'SelectBestReplica → Client::BatchGet');
        msg(1,3,'DistributedStorageBackend::BatchRead');
        local(3,'BatchReadOnce · 组装偏移、长度和目标切片');
        msg(3,4,'PosixFsAdapter::ReadAt → preadv');
        data(4,1,'读入可直接写入的主机缓冲区');
        back(3,1,'逐 key 读结果');
        group('03　完成读取','设备目标先经主机暂存');
        local(1,'校验数据和租约，按需拷贝至设备');
        value='写入时 Master 为 DFS 副本分配文件位置。读端用描述符中的 file_path、offset 和 object_size 访问共享文件。';
      } else if(key==='disk') {
        lanes.push(['读线程池','请求端进程','读线程'],['文件后端','StorageBackend','文件后端']);
        group('02　选择 DISK','每个副本携带文件路径和长度');
        local(1,'SelectBestReplica → 分配主机暂存区');
        local(1,'Client::BatchGet → TransferSubmitter');
        msg(1,3,'submitFileReadOperation · 提交文件读任务');
        msg(3,4,'StorageBackend::LoadObject(path, slices, length)');
        local(4,'打开文件 → vector_read');
        data(4,1,'文件内容写入请求端暂存区');
        back(3,1,'完成读取任务');
        group('03　完成读取','数据拷入上层提供的地址');
        local(1,'校验数据和租约，再拷贝至目标缓冲区');
        value='启用 root_fs_dir 时，Master 在分配 DISK 副本时生成文件路径。请求端需要能访问该路径。';
      } else {
        lanes.push(['内存持有端','远端内存','内存持有端']);
        group('02　选择 MEMORY','远端副本 · 本地热缓存未命中');
        local(1,'SelectBestReplica → Client::BatchGet');
        msg(1,3,'Transfer Engine READ · 远端地址与长度');
        data(3,1,'从远端内存传至目标缓冲区');
        local(1,'检查读租约和可选校验和');
        value='Master 维护内存副本的位置和状态。读端选中该副本后直接读取，无需 FileStorage 或文件后端参与。';
      }
      back(1,0,'按输入顺序返回各 key 的字节数或错误码');
    }
    return {lanes,rows,topic,value};
  }
  function dfsWrite(key){
    const lanes=clientLanes.slice();
    const rows=[];
    const group=(caption,extra)=>rows.push({caption,extra});
    const msg=(a,b,txt,kind='call')=>rows.push({a,b,txt,kind});
    const local=(a,txt)=>msg(a,a,txt);
    const back=(a,b,txt)=>msg(a,b,txt,'reply');
    const data=(a,b,txt)=>msg(a,b,txt,'data');
    const mixed=key==='partial', only=key==='only', memfail=key==='memfail';
    const device=key==='device';
    const single=memfail||key==='full'||key==='layer';
    const keys=single?'[K]':'[A, B]';
    const cfg='replica_num = '+(only?0:1)+'　dfs_replica_num = 1';
    config.textContent=cfg;
    if(key==='layer'){
      group('01　分段写入','显式请求 DFS 副本');
      msg(0,1,'batch_put_session_start([K], sizes, config)');
      local(1,'检查 dfs_replica_num > 0');
      back(1,0,'返回 [-600] · INVALID_PARAMS');
      return {lanes,rows,topic:'请求未提交',value:'RealClient 在创建写会话时拒绝 DFS 配置，未向 Master 申请空间。'};
    }
    group('01　申请副本',single?'新 key K · 默认租户':'新 key A、B · 默认租户');
    msg(0,1,'batch_put_from('+keys+', ptrs, sizes, config)');
    msg(1,2,'拆分 Slice → Client::BatchPut');
    msg(2,3,'StartBatchPut → RPC BatchPutStart');
    if(key==='full'){
      local(3,'dfs_manager_.Allocate 未找到足够的连续空间');
      back(3,2,'NO_AVAILABLE_HANDLE');
      back(2,1,'该 key 分配失败，跳过传输');
      back(1,0,'返回 [-200]');
      return {lanes,rows,topic:'未分配',value:'示例中 Master 最终没有可用的 DFS 区间，客户端不向内存或 DFS 写入该 key。'};
    }
    local(3,'dfs_manager_.Allocate · 登记 PROCESSING');
    back(3,2,only?'DFS 文件路径、偏移、长度':'内存地址 + DFS 文件路径、偏移、长度');
    if(!only){
      lanes.push(['内存副本','远端内存','内存']);
      group('02　写内存','等待本批内存传输结束');
      data(2,4,'SubmitTransfers → Transfer Engine WRITE');
      back(4,2,memfail?'WaitForTransfers · TRANSFER_FAIL':'WaitForTransfers · 内存写入完成');
    }
    if(memfail){
      group('03　撤销副本','该 key 跳过 DFS 写入');
      local(2,'SubmitDfsWrites · 排除内存传输失败的 K');
      msg(2,3,'BatchPutRevoke([K], ALL)');
      local(3,'撤销 K 的内存和 DFS 预留');
      back(3,2,'撤销成功');
      back(2,1,'TRANSFER_FAIL');
      back(1,0,'返回 [-800]');
      return {lanes,rows,topic:'未发布',value:'示例中内存传输返回 TRANSFER_FAIL，客户端没有对 K 调用 DFS BatchWrite。'};
    }
    const dfs=lanes.length, file=dfs+1;
    lanes.push(['DFS 后端','请求端进程','后端'],['共享文件','POSIX','文件']);
    group((only?'02':'03')+'　写 DFS',device?'设备数据先复制到主机':'主机数据按描述符偏移写入');
    local(2,'SubmitDfsWrites → WriteDfsReplicas');
    if(device)local(2,'D2H · 设备切片复制到主机暂存区');
    msg(2,dfs,'DistributedStorageBackend::BatchWrite');
    local(dfs,'校验对象长度，组装 iovec');
    data(dfs,file,'PosixFsAdapter::WriteAt → pwritev');
    back(file,dfs,mixed?'A 写入成功，B 写入失败':'返回写入字节数');
    back(dfs,2,mixed?'A 成功 · B 返回 FILE_WRITE_FAIL':'DFS 写入完成');
    group((only?'03':'04')+'　提交结果',mixed?'按 key 分组提交与撤销':'所有请求的副本均写成功');
    local(2,'FinalizeBatchPut · 汇总各副本状态');
    msg(2,3,mixed?'BatchPutEnd([A], ALL)':'BatchPutEnd([A, B], ALL)');
    local(3,(mixed?'A':'A、B')+' · PROCESSING → COMPLETE');
    back(3,2,'提交成功，副本可读');
    if(mixed){
      msg(2,3,'BatchPutRevoke([B], ALL)');
      local(3,'撤销 B 的内存和 DFS 副本');
      back(3,2,'撤销成功');
    }
    back(2,1,mixed?'A 成功，B 写失败':'写入成功');
    back(1,0,mixed?'按 A、B 顺序返回 [0, -1103]':'返回 [0, 0]');
    const value=mixed?'A 的两个副本均可读。B 虽已完成内存传输，但 DFS 写失败，两个副本都不发布。':
      only?'A、B 各自只有一个 DFS 副本。Master 提交元数据后，其他客户端可按文件位置读取。':
      device?'写 DFS 使用主机暂存区。内存副本和 DFS 副本在 Master 提交后一起可读。':
      '内存和 DFS 副本一起发布。POSIX 写入完成后，客户端不会额外调用 fsync。';
    return {lanes,rows,topic:mixed?'部分成功':'已发布',value};
  }
  function bufferPlan(key){
    const rows=[];
    const g=(caption,extra)=>rows.push({caption,extra});
    const m=(a,b,txt,kind='call')=>rows.push({a,b,txt,kind});
    if(key==='npu'||key==='host'){
      const device=key==='npu';
      const lanes=[
        [device?'NPU 源地址':'主机源地址','上层缓冲区','源缓冲区'],
        ['Client','client_service.cpp','Client'],
        ['内存副本','远端内存','内存副本'],
        ['暂存池','PinnedBufferPool','暂存池'],
        ['DFS 后端','POSIX','DFS 后端']
      ];
      g('01　原始地址','内存与 DFS 双副本');
      m(0,1,'batch_put_from → op.slices');
      m(1,2,'Transfer Engine WRITE · 读取原始切片','data');
      m(2,1,'内存写入完成','reply');
      g('02　准备 DFS 输入','WriteDfsReplicas 逐片检查指针');
      m(1,1,'FindDeviceForPointer(slice.ptr)');
      if(device){
        m(1,3,'Acquire(slice.size)');
        m(3,1,'返回主机地址 buffer.data','reply');
        m(0,3,'aclrtMemcpy · Device → Host','data');
        m(1,1,'host_slices 加入 buffer.data');
      }else{
        m(1,1,'host_slices 沿用 slice.ptr');
      }
      g('03　按偏移写入','源地址来自请求端');
      m(1,4,'BatchWrite · 传递主机切片和 DFS 描述符');
      m(device?3:0,4,device?'pwritev 使用暂存池中的数据':'pwritev 使用上层主机数据','data');
      m(4,1,'返回每个 key 的结果','reply');
      if(device)m(1,3,'Release · 归还暂存缓冲区');
      if(!device)lanes[3]=['暂存池','本次未使用','未使用'];
      return {lanes,rows,topic:'DFS 源地址',value:device?'Client 逐 Slice 申请主机缓冲区并同步执行 D2H。固定内存分配失败时，缓冲池可退回普通主机内存。':'主机切片保留调用方传入的地址和偏移。DFS 不会从已经写好的远端内存副本回读。'};
    }
    const one=key==='iov';
    const lanes=[['Client','主机切片','Client'],['DFS 后端','BatchWrite','DFS 后端'],['POSIX 适配器','WriteAt','POSIX'],['共享文件','同一分片','共享文件']];
    g('01　构造请求',one?'K 包含两个 4 KiB 切片':'A、B 各 4 KiB，文件位置相邻');
    m(0,1,one?'K → [Slice 1, Slice 2]':'A → [Slice 1]，B → [Slice 2]');
    m(1,1,one?'为 K 组装两个 iovec':'按 key 分别构造 DfsIoOp');
    g('02　正常写入',one?'源地址可离散，文件区间连续':'一个 BatchWrite，两个独立写请求');
    m(1,2,one?'WriteAt(K, iovcnt = 2, offset = 0)':'WriteAt(A, iovcnt = 1, offset = 0)');
    m(2,3,one?'pwritev · [0, 8192)':'pwritev · [0, 4096)','data');
    m(3,2,one?'8192 字节':'4096 字节','reply');
    m(2,1,one?'K 成功':'A 成功','reply');
    if(!one){
      m(1,2,'WriteAt(B, iovcnt = 1, offset = 4096)');
      m(2,3,'pwritev · [4096, 8192)','data');
      m(3,2,'4096 字节','reply');
      m(2,1,'B 成功','reply');
    }
    m(1,0,one?'返回 K 的结果':'返回 A、B 各自的结果','reply');
    return {lanes,rows,topic:'示例范围',value:one?'POSIX 分片写入、无短写或重试。单个 key 的多个切片可用一次 pwritev 顺序写入。':'POSIX 分片写入、无短写或重试。当前实现逐 key 写入，PinnedBufferPool 只复用缓冲区，不合并跨 key 的 I/O。'};
  }
  function draw(){
    const w=Math.floor(holder.getBoundingClientRect().width);
    if(w<1) return;
    const compact=w<390, fs=w<560?12:13;
    const {lanes,rows,topic,value}=model();
    const small=w<Math.max(490,lanes.length*100);
    const master=lanes.findIndex(l=>l[0]==='Master');
    const focus=lanes.findIndex(l=>l[0]==='Client');
    const family=getComputedStyle(root).fontFamily;
    const width=(s,size=fs,weight=400)=>{
      meter.font=weight+' '+size+'px '+family;
      return Math.ceil(meter.measureText(s).width);
    };
    const edge=Math.min(68,Math.floor(w/(lanes.length*2)));
    const x=i=>Math.round(edge+(w-2*edge)*i/(lanes.length-1));
    const fragment=document.createDocumentFragment();
    const node=(name,attrs,txt,within=fragment)=>{
      const el=document.createElementNS(ns,name);
      for(const [k,v] of Object.entries(attrs)) el.setAttribute(k,v);
      if(txt!==undefined) el.textContent=txt;
      within.append(el);
      return el;
    };
    const fg='var(--foreground)', ctrl='var(--ctrl)', flow='var(--flow)';
    const sub='var(--sub)', bg='var(--background)';
    function textAt(cx,y,txt,size=fs,color=fg,weight=400,anchor='middle'){
      return node('text',{x:cx,y,'font-size':size,fill:color,'font-weight':weight,'text-anchor':anchor},txt);
    }
    const lines=node('g',{'aria-hidden':'true'});
    const top=small?34:49;
    const hw=Math.min(edge-3,64);
    const names=[];
    let pending;
    root.querySelector('.nr-task').hidden=!rows.some(r=>r.kind==='submit');
    lanes.forEach(([name,role,mini],i)=>{
      const c=i===focus||i===master?ctrl:i>master&&master>=0?flow:'var(--sub)';
      node('rect',{x:x(i)-hw,y:1,width:hw*2,height:top-1,rx:6,fill:'color-mix(in srgb,'+c+' 10%,'+bg+')'});
      textAt(x(i),small?22:21,small?mini:name,small?(w<365?11:12):14,fg,600);
      if(!small) textAt(x(i),39,role,width(role,12)>2*hw-3?11:12,sub);
    });
    let y=top+7;
    for(const r of rows) {
      if(r.caption) {
        const stack=width(r.caption,fs,600)+width(r.extra,fs)+34>w;
        const h=stack?44:28;
        node('rect',{x:0,y,width:w,height:h,rx:5,fill:'var(--soft)'});
        textAt(9,y+18,r.caption,fs,fg,600,'start');
        textAt(stack?9:w-9,y+(stack?35:18),r.extra,fs,sub,400,stack?'start':'end');
        y+=h+3;
        names.push(r.caption+'，'+r.extra);
        continue;
      }
      const self=r.a===r.b, isData=r.kind==='data', from=x(r.a), to=x(r.b);
      const dir=to>from?1:-1, color=isData?flow:ctrl;
      const possible=self?w-45:w-16;
      const usedSize=width(r.txt)>possible?11:fs;
      const tw=width(r.txt,usedSize);
      const labelW=tw+8;
      const mid=(from+to)/2;
      const box=(cx,ty)=>{
        const center=Math.min(w-labelW/2-2,Math.max(labelW/2+2,cx));
        node('rect',{x:center-labelW/2,y:ty-14,width:labelW,height:19,rx:3,fill:bg});
        textAt(center,ty,r.txt,usedSize,self?sub:fg);
      };
      if(self) {
        let d=(from+34+tw<=w)?1:-1;
        const fits=d===1 || from-34-tw>=0;
        if(!fits) d=from>w/2?-1:1;
        const cy=y+(fits?15:27);
        const a=from+d*3,b=from+d*18;
        node('path',{d:'M'+a+' '+(cy-6)+' H'+b+' V'+(cy+6)+' H'+a+' m'+(5*d)+' -4 l'+(-5*d)+' 4 l'+(5*d)+' 4',stroke:ctrl,'stroke-width':1.45,fill:'none','stroke-linejoin':'round','stroke-linecap':'round'});
        box(fits?from+d*(29+tw/2):from,y+(fits?20:15));
        y+=fits?31:40;
      } else {
        const end=to-4*dir;
        const ay=y+23;
        if(r.kind==='submit')pending=ay;
        if(r.kind==='wait'&&pending!==undefined){
          node('rect',{x:to-3,y:pending,width:6,height:ay-pending,rx:2,fill:'color-mix(in srgb,var(--ctrl) 44%,var(--background))'},undefined,lines);
          pending=undefined;
        }
        box(mid,y+15);
        node('line',{x1:from+4*dir,x2:end,y1:ay,y2:ay,stroke:color,'stroke-width':isData?2.8:1.55,'stroke-dasharray':r.kind==='reply'?'5 4':'none'});
        node('path',{d:'M'+(end-7*dir)+' '+(ay-4)+' L'+end+' '+ay+' L'+(end-7*dir)+' '+(ay+4),stroke:color,fill:'none','stroke-width':isData?2.65:1.6,'stroke-linecap':'round','stroke-linejoin':'round'});
        y+=compact?33:34;
      }
      names.push(lanes[r.a][0]+(self?'内部调用':'到'+lanes[r.b][0])+'，'+r.txt);
    }
    lanes.forEach((_,i)=>node('line',{x1:x(i),x2:x(i),y1:top,y2:y,stroke:i===focus?'var(--ctrl)':'var(--faint)','stroke-width':i===focus?1.6:1,'stroke-dasharray':'3 4'},undefined,lines));
    svg.setAttribute('viewBox','0 0 '+w+' '+y);
    svg.setAttribute('height',y);
    svg.setAttribute('aria-label',names.join('。'));
    svg.replaceChildren(fragment);
    root.querySelector('[data-topic]').textContent=topic;
    root.querySelector('[data-value]').textContent=value;
    root.querySelector('.nr-bytes').hidden=!rows.some(r=>r.kind==='data');
  }
  sync();
  // Report the body height after the plugin measures the previous viewport.
  let resizeFrame;
  new ResizeObserver(()=>{
    cancelAnimationFrame(resizeFrame);
    resizeFrame=requestAnimationFrame(()=>{
      const betterHtmlHeight=Math.ceil(document.body.getBoundingClientRect().height);
      if (betterHtmlHeight>0) parent.postMessage({betterHtmlHeight},'*');
    });
  }).observe(document.body);
  let prev=0;
  new ResizeObserver(([r])=>{if(prev!==r.contentRect.width){prev=r.contentRect.width;draw()}}).observe(holder);
})();
</script>
</body>
</html>
```

## 原生批量读写

**写入。** 新 key 通过 [batch_put_from](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/real_client.cpp#L6291-L6337) 进入 [Client::BatchPut](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/client_service.cpp#L4195-L4295)。Master 返回地址和副本描述符，客户端通过 Transfer Engine 写数据。每个 key 独立决定 [提交或撤销](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/client_service.cpp#L3882-L3932)。例如 A 写成功、B 传输失败且撤销成功时，上层收到 `[0, -800]`。多个缓冲区一次提交完整对象时，使用 `batch_put_from_multi_buffers` 和 `batch_get_into_multi_buffers`。

**读取。** 上层传入 `batch_get_into(keys, buffer_ptrs, sizes)`。[RealClient](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/real_client.cpp#L7264-L7286) 调用同一进程内的 [Client::BatchQuery](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/client_service.cpp#L1667-L1708)，经 MasterClient 向 [Master 批量查询副本](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/master_service.cpp#L5212-L5239)。Master 返回可读副本和读租约，RealClient [逐 key 选择副本](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/include/replica_selection.h#L126-L194)。KV 数据由请求端直接获取。

| 选中副本 | Master 提供的定位信息 | 数据从哪里读 |
| --- | --- | --- |
| `LOCAL_DISK` | 持有端 RPC 地址、对象大小 | 跨进程读取时，持有端 [FileStorage::BatchGet](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/real_client.cpp#L11002-L11035) 将对象读入暂存区。请求端根据返回的传输端点和地址调用 [BatchGetOffloadObject](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/client_service.cpp#L5076-L5096) 拉取数据。 |
| `DFS` | 共享文件路径、偏移、长度、分片编号 | 请求端 [Client::BatchGet](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/client_service.cpp#L2219-L2226) 调用 `DistributedStorageBackend::BatchRead`，POSIX 路径按偏移读取。 |
| `DISK` | 文件路径、长度 | 请求端 [FilereadWorkerPool](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/transfer_task.cpp#L299-L347) 调用 `StorageBackend::LoadObject`。 |
| `MEMORY` | 传输端点、内存地址和长度 | 远端内存副本通过 Transfer Engine 写入目标缓冲区。 |

## Layerwise 批量读写

[会话式分段接口](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/docs/source/api-reference/python/mooncake-store.md#L3342-L3367) 把多个层的数据放在同一个 Block key 下。上层提供每一段的对象内偏移、缓冲区地址和长度。图中用 A、B 两个 Block 示范，每层各调用一次 Range 接口。

| 阶段 | 逐层读 | 逐层写 |
| --- | --- | --- |
| 开始 | `batch_get_session_start` 一次查回副本和租约 | `batch_put_session_start` 按完整 Block 大小申请空间 |
| 每层 | `batch_get_into_multi_buffer_ranges` 指定源偏移 | `batch_put_from_multi_buffer_ranges` 指定目标偏移 |
| 结束 | `batch_get_session_end` 清理本地记录 | 成功调用 `batch_put_session_end`，中断调用 `batch_put_session_revoke` |

在示例的内存路径中，逐层传输复用已选副本，不重复查询 Master。读端在[传输前](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/real_client.cpp#L7962-L7969)和[传输后](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/real_client.cpp#L8085-L8111)检查租约，过期项返回 `LEASE_EXPIRED (-707)`。调用方应丢弃该项结果并重建会话。写端在 [end 或 revoke](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/real_client.cpp#L8962-L8986) 时停止接收新分段，等待在途写入结束后再通知 Master。

## DFS 整对象与逐层读写

**整对象读。** 请求端按 Master 返回的文件路径、偏移和长度读取。目标为后端支持的主机缓冲区时可直接读入，设备目标使用主机暂存区，再复制到设备。

**逐层读。** [会话优先选择完整内存副本，其次是 DFS](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/real_client.cpp#L587-L607)。选中 DFS 时，RealClient 对每个 key 计算[覆盖请求区间的最小窗口](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/real_client.cpp#L8114-L8158)，调用 [BatchReadFileReplicaRanges](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/client_service.cpp#L6394-L6410)。后端以[文件基准偏移加对象内窗口偏移](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/storage/distributed/distributed_storage_backend.cpp#L1236-L1253)读取，随后[分发到各目标缓冲区](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/real_client.cpp#L8559-L8574)。读取离散区间时，窗口可能包含未请求的间隔。

**逐层写。** `batch_put_session_start` 在 [dfs_replica_num > 0](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/real_client.cpp#L8682-L8691) 时返回 `INVALID_PARAMS (-600)`，请求在 RealClient 终止。写入 DFS 可先提交完整对象，再按层读取。

**整对象写。** 图中以新 key、默认租户和 POSIX 共享文件为例。Master 在 [PutStart 阶段分配 DFS 空间](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/master_service.cpp#L5475-L5486)，副本状态为 `PROCESSING`。内存与 DFS 双副本配置下，[Client::BatchPut](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/client_service.cpp#L4271-L4295) 等待内存传输完成，再写 DFS。客户端逐 key 汇总结果，成功的 key 通过 [PutEnd](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/master_service.cpp#L6603-L6656) 变为 `COMPLETE`，传输失败的 key 撤销已分配的副本。

以 `batch_put_from` 为例，内存写和 DFS 写共用上层传入的源切片。即使内存副本已写成功，DFS 写也无需回读该副本。

- **主机源地址**直接沿用 `slice.ptr`。对设备地址，[WriteDfsReplicas](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/client_service.cpp#L3572-L3622) 逐片从 `PinnedBufferPool` 申请主机缓冲区。Ascend 通过 [aclrtMemcpy](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/device/ascend_accelerator_device.cpp#L52-L82) 同步执行 D2H。
- **POSIX 分片写入**按 key 组装 [iovec 列表](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/storage/distributed/distributed_storage_backend.cpp#L902-L969)。同一对象的离散切片可通过 [pwritev](https://github.com/kvcache-ai/Mooncake/blob/ac733f9dce28150317971f2d8840958513e7346e/mooncake-store/src/storage/distributed/posix_fs_adapter.cpp#L128-L145) 写入连续文件区间。不同 key 即使在同一文件内相邻，当前也分别提交。写入成功不包含额外的 `fsync` 保证。

## UCM 外部 KV 读写

对应PR #6866 草案和 [UCM KVClient 插件 dd7b225c](https://github.com/ModelEngine-Group/unified-cache-management/blob/dd7b225ca3207823dea399d259ac8e8da64a2404/kv_semantics/src/mooncake/kvclient_plugin.cc#L254-L341)。图中假设已启用插件，缓冲区已注册，模型布局、命名空间和传输后端支持示例中的偏移。图示描述接口调用和成功或失败条件，不代表特定设备的实测结果。

- **批量写。** [Client 先提交外部写](https://github.com/nrj868/Mooncake/blob/1aec32910b1510ac6a73a282c56a0e225018e47b/mooncake-store/src/client_service.cpp#L4171-L4173)，再执行原生分配、传输和提交。[等待已提交的外部任务](https://github.com/nrj868/Mooncake/blob/1aec32910b1510ac6a73a282c56a0e225018e47b/mooncake-store/src/client_service.cpp#L445-L465)后按 key 合并结果。普通整对象写只需任一路成功，两路都失败时保留原生错误。
- **批量读。** 优先使用就绪的原生副本。仅在原生查询返回 [OBJECT_NOT_FOUND 或 REPLICA_IS_NOT_READY](https://github.com/nrj868/Mooncake/blob/1aec32910b1510ac6a73a282c56a0e225018e47b/mooncake-store/src/client_external_store.cpp#L37-L41) 时回退。混合命中时，[先提交外部异步读](https://github.com/nrj868/Mooncake/blob/1aec32910b1510ac6a73a282c56a0e225018e47b/mooncake-store/src/real_client.cpp#L7544-L7575)，再执行原生读取，最后按输入顺序合并。已选原生副本的传输失败直接返回错误。
- **逐层读。** 会话开始时对回退项调用 `exists_async`，命中后缓存 [ExternalReadSource](https://github.com/nrj868/Mooncake/blob/1aec32910b1510ac6a73a282c56a0e225018e47b/mooncake-store/src/real_client.cpp#L7967-L7984)。每层通过 [get_ranges_async](https://github.com/nrj868/Mooncake/blob/1aec32910b1510ac6a73a282c56a0e225018e47b/mooncake-store/src/real_client.cpp#L8768-L8785) 读取所需区间，原生命中项仍使用原生描述符和租约。
- **逐层写。** 原生申请失败且没有待撤销的预留时，可建立 [external_only 会话](https://github.com/nrj868/Mooncake/blob/1aec32910b1510ac6a73a282c56a0e225018e47b/mooncake-store/src/real_client.cpp#L8991-L9007)。每层提交 `put_ranges_async`，执行可用的原生传输，等待并[分别记录两路失败](https://github.com/nrj868/Mooncake/blob/1aec32910b1510ac6a73a282c56a0e225018e47b/mooncake-store/src/real_client.cpp#L9171-L9218)。同一个 key 需要至少一路接收所有已提交分段。结束时[撤销不完整的原生副本](https://github.com/nrj868/Mooncake/blob/1aec32910b1510ac6a73a282c56a0e225018e47b/mooncake-store/src/real_client.cpp#L9328-L9382)，只对完整的原生内存副本做 `BatchPutEnd`。

插件把分段请求的 `object_offset` 映射到 [KVBuffer.offset](https://github.com/ModelEngine-Group/unified-cache-management/blob/dd7b225ca3207823dea399d259ac8e8da64a2404/kv_semantics/src/mooncake/kvclient_plugin.cc#L154-L181)，读写分别调用 `LoadAsync` 和 `StoreAsync`。当前插件 ABI 以 `wait` 收取任务结果，未定义单独的外部会话提交或撤销回调。
