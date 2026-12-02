// 在 ego-browser nodejs 环境执行，由 ups_pod.py 生成UTF-8入口模块。
import fs from "node:fs/promises";
import path from "node:path";
import { createHash, randomUUID } from "node:crypto";
import { Prefetcher } from "./ups_pod_prefetch.mjs";

// Keep successful queries at full speed. Only temporary UPS errors use a
// slower backoff so the error page is not refreshed and refilled repeatedly.
export const QUERY_RETRY_DELAYS=[5000,10000,20000,30000,60000];

// Only query actions are retried; identity checks, proof capture, disconnected
// browsers, lost control and manual challenges must still propagate.
export function isRecoverableQueryError(error) {
  const message=String(error);
  if(error.manualRequired || /EGO_.*(?:CONTROL|INACTIVE|UNASSIGNED)|access denied|captcha|human verification|browser.*(?:closed|disconnect)|target closed/i.test(message)) return false;
  return /ElementResolutionError|page\.(?:click|fill|goto|reload).*timed out|Navigation.*(?:timeout|timed out)|net::ERR_(?:TIMED_OUT|CONNECTION_RESET|NETWORK_CHANGED)/i.test(message);
}

export function createQueryCooldown(isStopped, now=()=>Date.now(), sleep=ms=>new Promise(r=>setTimeout(r,ms))) {
  let until=0;
  async function wait() {
    while(!isStopped()&&now()<until) await sleep(Math.min(1000,until-now()));
  }
  return {wait, defer(ms) {until=Math.max(until,now()+ms);}};
}

// The error/landing page uses a textarea, not the Track Again input from
// shipment details. UPS attaches the landing-page handler to the inner span.
export function findQueryControls() {
  const text=document.body?.innerText||'';
  const visible=e=>e.getBoundingClientRect().width>0&&e.getBoundingClientRect().height>0;
  if(/verify (?:that )?you(?: are|'re) (?:a )?human|access denied|pardon our interruption|unusual traffic|验证您是人类|完成安全验证/i.test(text)||
    [...document.querySelectorAll('iframe[src*="recaptcha"][src*="bframe"],iframe[title*="challenge"]')].some(visible)) return null;
  const usable=e=>!!e&&!e.disabled&&e.getAttribute('aria-disabled')!=='true'&&
    e.getBoundingClientRect().width>0&&e.getBoundingClientRect().height>0;
  const again=document.querySelector('#stApp_trackAgain_trackingNumEntry');
  const arrow=document.querySelector('#stApp_trackAgain_getTrack');
  if(usable(again)&&usable(arrow)) return {
    input:'#stApp_trackAgain_trackingNumEntry',button:'#stApp_trackAgain_getTrack',kind:'track_again'
  };
  const input=document.querySelector('#stApp_trackingNumber');
  const labels=[...document.querySelectorAll('main form button span.btnText')]
    .filter(e=>usable(e)&&e.textContent.trim()==='Track'&&usable(e.closest('button'))&&
      e.closest('form')===input?.closest('form'));
  if(usable(input)&&labels.length===1) return {
    input:'#stApp_trackingNumber',button:'main form button span.btnText:text-is("Track")',kind:'tracking_form'
  };
  return null;
}

export async function waitForQueryResult(inspect,isStopped,now=()=>Date.now(),sleep=ms=>new Promise(r=>setTimeout(r,ms))) {
  const deadline=now()+36000;
  let state,errorSince=null;
  do {
    if(isStopped()) return {status:'cancelled'};
    state=await inspect();
    if(state.status==='query_unavailable') {
      // A previous error can remain visible while the newly clicked query is
      // starting. Require a persistent error instead of ending on the first poll.
      errorSince ??= now();
      if(now()-errorSince>=3000) return state;
    } else {
      errorSince=null;
      if(state.status!=='pending') return state;
    }
    await sleep(250);
  } while(now()<deadline);
  return state.status==='pending'?{...state,status:'no_pod_or_timeout'}:state;
}

// A single, short browser evaluation. Waiting happens in Node so one slow UPS
// page cannot hold ego's evaluation queue for all the other lanes.
export function inspectQuery(number) {
  const text=document.body?.innerText||'';
  const queryText=document.querySelector('main')?.innerText||text;
  const visible=e=>!!e&&e.getBoundingClientRect().width>0&&e.getBoundingClientRect().height>0;
  const challenge=[...document.querySelectorAll('iframe[src*="recaptcha"][src*="bframe"],iframe[title*="challenge"]')].some(visible);
  const lines=text.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
  const detailStart=lines.indexOf('Tracking Details');
  const numberLine=lines.indexOf(number,detailStart+1);
  // In the captured UPS layout the current banner is directly above the
  // matching tracking number. Timeline labels occur AFTER it and must never
  // decide shipment status. Unknown layouts remain pending for diagnosis.
  const shipmentStatus=detailStart>=0&&numberLine>detailStart&&numberLine-detailStart<=12?lines[numberLine-1]:'';
  const input=document.querySelector('#stApp_trackAgain_trackingNumEntry, #stApp_trackingNumber');
  const details={text,title:document.title||'',has_query_input:!!input,query_input_value:input?.value||'',shipment_status:shipmentStatus};
  if(challenge||/verify (?:that )?you(?: are|'re) (?:a )?human|access denied|pardon our interruption|unusual traffic|验证您是人类|完成安全验证/i.test(text)) return {...details,status:'manual_required'};
  if(/unable to complete your tracking request at this time|temporarily unavailable|service unavailable|暂时无法完成.*查询/i.test(queryText)) return {...details,status:'query_unavailable',query_error:'temporary_service_error'};
  const heading=document.querySelector('#stApp_copytrackingnumber');
  const matched=heading?.parentElement.innerText.split(/\s/)[0]===number;
  const button=[...document.querySelectorAll('button')].find(e=>visible(e)&&e.innerText.includes('Proof of Delivery'));
  if(matched&&button) {
    (button.querySelector('span.ups-cta')||button).click();
    return {...details,status:'ready'};
  }
  if(matched&&/^(Delayed|On the Way|On the Way: Delayed|Label Created|Out for Delivery|We Have Your Package|Unable to Deliver|Returning to Sender)$/i.test(shipmentStatus)) return {...details,status:'not_delivered'};
  // A confirmed claim is a shipment outcome, not a stalled query. Keep it
  // separate from not_delivered: no assertion about delivery can be made.
  // A matching proof button above still takes priority if UPS provides one.
  if(matched&&/^(Claim Issued|Investigation Opened)$/i.test(shipmentStatus)) return {...details,status:'pod_unavailable'};
  // A generic Invalid label beside an empty input is NOT a shipment verdict.
  if(!heading&&/could not locate|unable to locate|cannot locate|not a valid tracking|invalid tracking number|tracking number[ \t]+(?:is[ \t]+)?(?:invalid|not found)/i.test(queryText)) return {...details,status:'not_found'};
  // UPS sometimes retains its error banner but clears the explanatory message
  // after a submitted query. The live 20261113-182511 run ended on this layout.
  // Require the actual visible error region and landing form, not page-wide
  // text (the chat assistant may contain unrelated errors or tracking numbers).
  const errorRegion=document.querySelector('#stApp_error_tittle2 [role="region"][aria-label="Tracking Error"]');
  if(!heading&&document.querySelector('#stApp_trackingNumber')&&visible(errorRegion)) {
    return {...details,status:'query_unavailable',query_error:'tracking_error_without_result'};
  }
  return {...details,status:'pending'};
}

export function validatePrint(proof, printed, number) {
  if(proof.proof_tracking_number!==number || printed.number!==number || !printed.text.includes(number)) {
    throw Error('弹窗或打印版单号与请求单号不一致，未保存');
  }
  for(const marker of ['Proof of Delivery','Sincerely,','Tracking results provided by UPS as of']) {
    if(!printed.text.includes(marker)) throw Error('UPS打印证明内容不完整，未保存');
  }
  const normalize=s=>s.replace(/\s+/g,' ').trim();
  for(const value of [proof.service,proof.delivered_on,proof.delivered_to].filter(Boolean)) {
    if(!normalize(printed.text).includes(normalize(value))) throw Error('打印证明缺少弹窗中的关键字段，未保存');
  }
}

export function inspectPrint(number) {
  const actual=document.querySelector('#stApp_PODtxtTrackingNumber')?.innerText.trim();
  const ready=[...document.querySelectorAll('img')].every(i=>i.complete&&i.naturalWidth>0)&&
    [...document.querySelectorAll('link[rel=stylesheet]')].every(l=>l.sheet!==null)&&document.fonts.status==='loaded';
  if(actual!==number||!ready) return {number:actual,resources_ready:ready};
  return {number:actual,resources_ready:true,text:document.body.innerText,
    fields:[...document.querySelectorAll('#stApp_podModal strong,#stApp_podModal p')].map(e=>e.innerText.trim()).filter(Boolean)};
}

export async function waitForPrintResult(inspect,number,now=()=>Date.now(),sleep=ms=>new Promise(r=>setTimeout(r,ms))) {
  const deadline=now()+90000;
  do {
    const state=await inspect();
    if(state.number===number&&state.resources_ready&&typeof state.text==='string') return state;
    await sleep(250);
  } while(now()<deadline);
  throw Error('UPS打印页未完整加载或单号不匹配');
}

export async function readProof(number) {
  const start=Date.now();
  while(Date.now()-start<10000) {
    const node=document.querySelector('#stApp_PODtxtTrackingNumber');
    const body=document.querySelector('#stApp_podModal');
    const box=body?.closest('.modal-content');
    const printable=[...document.querySelectorAll('button')].some(e=>e.textContent.includes('Print this page'));
    if(node?.textContent.trim()===number && box && printable) {
      const value=id=>document.getElementById(id)?.textContent?.trim()||'';
      return {proof_tracking_number:value('stApp_PODtxtTrackingNumber'),
        service:value('stApp_PODtxtService'),delivered_on:value('stApp_PODtxtDeliveredOn'),
        delivered_to:value('stApp_PODtxtAddress'),text:box.textContent};
    }
    await new Promise(r=>setTimeout(r,50));
  }
  throw Error('签收证明内容未就绪或单号不匹配，未打印');
}

async function evaluateReady(page,fn,arg) {
  const result=await page.cdp('Runtime.evaluate',{
    expression:`(${fn.toString()})(${JSON.stringify(arg)??'undefined'})`,
    awaitPromise:true,returnByValue:true
  });
  if(result.exceptionDetails) throw Error(result.exceptionDetails.exception?.description||result.exceptionDetails.text);
  return result.result.value;
}

// Serialized into the page by ego. Check animations on every ancestor: UPS animates
// the dialog wrapper, while the measured rectangle belongs to its child.
export async function waitForProofLayout() {
  const start=performance.now();
  let last=null, stableSince=null;
  while (performance.now()-start<10000) {
    const body=document.querySelector('#stApp_podModal');
    const box=body?.closest('.modal-content');
    if (box) {
      const r=box.getBoundingClientRect();
      let moving=false;
      for (let e=box;e;e=e.parentElement) {
        if(e.getAnimations().some(a=>a.playState==='running'||a.playState==='pending')) moving=true;
      }
      const rect=[r.x,r.y,r.width,r.height];
      const unscaled=box.offsetWidth>0 && Math.abs(r.width-box.offsetWidth)<1;
      const images=[...box.querySelectorAll('img')].every(i=>i.complete&&i.naturalWidth>0);
      const same=last && rect.every((v,i)=>Math.abs(v-last[i])<0.1);
      if (!moving && unscaled && images && same) {
        stableSince ??= performance.now();
        if (performance.now()-stableSince>=350) return true;
      } else stableSince=null;
      last=rect;
    }
    await new Promise(resolve=>setTimeout(resolve,50));
  }
  throw Error('签收证明动画或布局未稳定，未打印');
}

export async function run(config) {
  const pdfDir=path.join(config.output,'PDF');
  const metaDir=path.join(config.output,'元数据');
  if(!config.byShipment) await fs.mkdir(pdfDir,{recursive:true});
  await fs.mkdir(metaDir,{recursive:true});
  const entry=config.spaceId==null?null:(await listTaskSpaces()).find(s=>s.id===config.spaceId);
  if(config.spaceId!=null&&!entry) throw Error('指定的浏览器空间不存在');
  const task = entry
    ? entry.ownership==='user' ? await claimTaskSpace(config.spaceId)
      : entry.ownership==='agentDelegatedToUser' ? await takeOverTaskSpace(config.spaceId)
      : await taskSpace(config.spaceId)
    : await taskSpace(`UPS本地采集-${Date.now()}`);
  console.log(`浏览器空间 ID: ${task.spaceId}`);
  let page;
  if (entry) {
    const tabs = await task.tabs();
    const tab = tabs.find(t => t.url.startsWith("https://www.ups.com/track"));
    if (!tab) throw Error("指定空间没有UPS跟踪页面");
    page = tab.label ? task.page(tab.label) : await task.adopt(tab.page);
  } else {
    page = task.page("p1");
  }
  let stopped = false, manualRequired = false, next = 0;
  const cooldown=createQueryCooldown(()=>stopped);
  let consecutiveFailures=0, outagePauses=0;
  const started = Date.now();
  const printSession=randomUUID();
  // Keep the configured parallelism. The launcher historically uses six lanes;
  // limiting this to four made the visible behavior differ from prior runs.
  const workers = Math.min(config.current ? 1 : (config.workers ?? 6), 6, config.numbers.length);
  const pages = [page];
  const candidates=(await task.tabs()).filter(t=>t.label && (t.url==='about:blank'||t.url.startsWith('https://www.ups.com/track')) && t.label!==page.label && t.openedBy==='agent');
  const eligible=await Promise.all(candidates.map(t=>t.url.startsWith('https://www.ups.com/track') ? true : task.page(t.label).evaluate(()=>
    !!document.querySelector('#stApp_trackAgain_trackingNumEntry') ||
    (location.href==='about:blank' && !document.querySelector('#stApp_podModal')))));
  const blanks=candidates.filter((t,i)=>eligible[i]);
  for(let i=1;i<workers;i++) pages.push(blanks[i-1] ? task.page(blanks[i-1].label) : await task.newPage());
  console.log(`并行查询页面: ${workers}`);
  const prefetch=config.prefetch ? new Prefetcher(page,config.numbers,config.requests??4) : null;
  if(prefetch && workers!==1) throw Error('会话预取模式只使用一个UPS渲染页面');
  if(prefetch) await prefetch.install();
  let writeQueue = Promise.resolve();
  const report = path.join(config.runDir, "结果.jsonl");
  async function record(row) {
    if(['query_unavailable','query_page_unrecognized','no_pod_or_timeout'].includes(row.status)) {
      consecutiveFailures++;
      if(consecutiveFailures>=6) {
        const delay=Math.min(60000*2**Math.min(outagePauses++,3),300000);
        cooldown.defer(delay);
        consecutiveFailures=0;
        console.log(`连续6单临时失败，所有查询统一休息${delay/1000}秒后自动恢复`);
      }
    } else if(['success','not_found','not_delivered','pod_unavailable'].includes(row.status)) {
      consecutiveFailures=0; outagePauses=0;
    }
    writeQueue = writeQueue.then(() => fs.appendFile(report, JSON.stringify(row) + "\n", "utf8"));
    await writeQueue;
    console.log(`${row.tracking_number}: ${row.status}${row.message ? " — " + row.message : ""}`);
  }
  async function lane(page, laneId) {
  const evalPage=(fn,arg)=>config.prefetch?evaluateReady(page,fn,arg):
    arg===undefined?page.evaluate(fn):page.evaluate(fn,arg);
  let initialized = (await page.url()).startsWith("https://www.ups.com/track");
  let printPage;
  async function query(number) {
    const begin=Date.now();
    const methods=[];
    const attempts=[];
    for(let retry=0;retry<=QUERY_RETRY_DELAYS.length;retry++) {
      await cooldown.wait();
      if(stopped) return {status:'cancelled',query_ms:Date.now()-begin};
      let state;
      const attemptStart=Date.now();
      try {
        state=await queryOnce(number);
      } catch(error) {
        if(!isRecoverableQueryError(error)) throw error;
        // Observe before recovery. An overlay can be a verification prompt;
        // preserve manual intervention even when the original click timed out.
        const observed=await evalPage(inspectQuery,number);
        if(observed.status==='manual_required') return observed;
        initialized=false;
        state={...observed,status:'query_unavailable',query_method:'query_action_failed',
          query_error:'query_action_timeout',query_action_error:String(error),query_ms:Date.now()-attemptStart};
      }
      methods.push(state.query_method);
      attempts.push({method:state.query_method,status:state.status,error:state.query_error,
        input_value:state.query_input_value,elapsed_ms:state.query_ms,action_error:state.query_action_error});
      if(state.status!=='query_unavailable'||retry===QUERY_RETRY_DELAYS.length) {
        return {...state,query_ms:Date.now()-begin,query_retries:retry,query_methods:methods,query_attempts:attempts};
      }
      // Failed form actions reset initialized so the next attempt loads the
      // requested shipment's URL instead of clicking the obscured form again.
      const delay=QUERY_RETRY_DELAYS[retry];
      cooldown.defer(delay);
      await fs.writeFile(path.join(config.runDir,`${number}-重试${retry+1}-页面.txt`),state.text,'utf8');
      const reason=state.query_error==='query_action_timeout'?'查询控件操作失败，将重新打开当前单号页面':
        state.query_error==='tracking_error_without_result'?'UPS仍显示Tracking Error但未返回结果':'UPS临时查询失败';
      console.log(`${number}: ${reason}，暂停新查询${delay/1000}秒后重试（${retry+1}/${QUERY_RETRY_DELAYS.length}）`);
      await cooldown.wait();
    }
  }
  async function queryOnce(number) {
    const begin=Date.now();
    const cached=prefetch ? await prefetch.apply(page,number) : null;
    let method='navigate';
    if(initialized) {
      await evalPage(()=>{
        document.querySelector('#stApp_podModal')?.closest('.modal-content')?.querySelector('button.close')?.click();
      });
      const controls=await evalPage(findQueryControls);
      if(controls) {
        // Real browser input updates Angular's form state. Verify the value
        // before clicking so a stale or different shipment is never submitted.
        await page.fill(controls.input,number);
        const filled=await evalPage(({selector,number})=>document.querySelector(selector)?.value===number,
          {selector:controls.input,number});
        if(!filled) throw Error('查询框单号与请求不一致，未提交');
        await page.click(controls.button,{label:'填写运单号后点击查询'});
        method=controls.kind;
      } else {
        const state=await evalPage(inspectQuery,number);
        if(state.status!=='query_unavailable') {
          return {...state,status:['manual_required','not_found'].includes(state.status)?state.status:'query_page_unrecognized',query_method:'no_form',query_ms:Date.now()-begin};
        }
        // Only fall back to navigation when the observed error has no usable form.
        initialized=false;
      }
    }
    if(!initialized) {
      await page.goto(`https://www.ups.com/track?tracknum=${number}&loc=en_US&requester=QUIC`,{waitUntil:'domcontentloaded',timeout:60000});
      initialized=true;
    }
    const state=await waitForQueryResult(()=>evalPage(inspectQuery,number),()=>stopped);
    if(['not_found','not_delivered','pod_unavailable'].includes(state.status)) {
      // Error/result pages have different controls. Start the next shipment via
      // its normal URL instead of assuming Track Again still exists.
      initialized=false;
    }
    return {...state,...cached,query_method:method,query_ms:Date.now()-begin};
  }
  async function capture(number, timings) {
    const begin=Date.now();
    // The official print document is checked separately; source animation is
    // irrelevant to its layout, but source identity must already be correct.
    const proof = await evalPage(readProof,number);
    if (proof.proof_tracking_number !== number) {
      return {status:"number_mismatch", proof_tracking_number:proof.proof_tracking_number,
        message:"证明内单号与请求单号不同，未保存为成功文件"};
    }
    timings.proof_ms=Date.now()-begin;
    const printStart=Date.now();
    // UPS opens its own print-only document, then calls print() and close().
    // Keep that original document alive and send it to Chrome's PDF printer
    // directly, instead of opening a native print dialog for each shipment.
    const popupWait=printPage ? null : page.waitForEvent('popup',{timeout:60000});
    popupWait?.catch(()=>{});
    await evalPage(printName=>{
      if(window.__upsPodOriginalOpen) throw Error('打印拦截器已存在，请重载查询页面后再试');
      window.__upsPodOriginalOpen=window.open;
      window.open=function(...args){
        const popup=window.__upsPodOriginalOpen.apply(this,[args[0],printName,...args.slice(2)]);
        if(popup && (!args[0] || args[0]==='about:blank')) {
          popup.print=()=>{};
          popup.close=()=>{};
        }
        return popup;
      };
      const button=[...document.querySelectorAll('button')].find(e=>e.innerText.includes('Print this page'));
      if(!button) throw Error('UPS打印按钮不存在');
    },`ups-pod-print-${printSession}-${page.label}`);
    let popup, printProof, bytes;
    try {
      const click=await page.cdp('Runtime.evaluate',{expression:`(()=>{const b=[...document.querySelectorAll('button')].find(e=>e.innerText.includes('Print this page'));(b.querySelector('span.ups-cta')||b).click();})()`,userGesture:true});
      if(click.exceptionDetails) throw Error('UPS打印按钮调用失败');
      popup=printPage ?? await popupWait;
      printPage=popup;
      printProof=await waitForPrintResult(()=>popup.evaluate(inspectPrint,number),number);
      validatePrint(proof,printProof,number);
      const result=await popup.cdp('Page.printToPDF',{
        printBackground:true, paperWidth:8.27,paperHeight:11.69,
        marginTop:0.4,marginBottom:0.4,marginLeft:0.4,marginRight:0.4
      });
      bytes=Buffer.from(result.data,'base64');
      if(bytes.length<=1000 || bytes.subarray(0,5).toString()!=='%PDF-' || !bytes.subarray(-1024).includes(Buffer.from('%%EOF'))) {
        throw Error('打印返回的PDF文件不完整，未保存');
      }
    } finally {
      await evalPage(()=>{window.open=window.__upsPodOriginalOpen;delete window.__upsPodOriginalOpen;});
      // Keep the lane's print-only page for the next UPS print action.
    }
    const shipment=config.byShipment?config.shipments[number]:null;
    const targetPdfDir=config.byShipment?(shipment?path.join(config.output,'Shipment',shipment):path.join(config.output,'Shipment待确认')):pdfDir;
    await fs.mkdir(targetPdfDir,{recursive:true});
    const pdf=path.join(targetPdfDir,number+'.pdf');
    const temporary=path.join(targetPdfDir,number+'.part.pdf');
    await fs.writeFile(temporary,bytes);
    await fs.rename(temporary,pdf);
    const meta={...proof, status:"success", capture_version:3, format:'pdf', shipment:config.byShipment?(shipment||null):undefined, shipment_candidates:config.byShipment?config.shipmentMappings[number]:undefined, print_text:printProof.text,
      print_fields:printProof.fields, sha256:createHash('sha256').update(bytes).digest('hex'), tracking_number:number, pdf,
      source_url:await page.url(), captured_at:new Date().toISOString(),
      requested_url:`https://www.ups.com/track?tracknum=${number}&loc=en_US&requester=QUIC`,
      excel:config.excel, sheet:config.sheet, source_rows:config.sources[number], lane:laneId, timings};
    timings.print_ms=Date.now()-printStart;
    const metaTemporary=path.join(metaDir,number+'.part.pdf.json');
    await fs.writeFile(metaTemporary,JSON.stringify(meta,null,2),"utf8");
    await fs.rename(metaTemporary,path.join(metaDir,number+'.pdf.json'));
    return meta;
  }
  let completed=0;
  while (!stopped && next<config.numbers.length) {
    const number=config.numbers[next++];
    const itemStart=Date.now(), timings={};
    const base={tracking_number:number,captured_at:new Date().toISOString(),lane:laneId};
    try {
      if (completed>0 && config.interval) await new Promise(resolve=>setTimeout(resolve,config.interval));
      if(stopped) break;
      if (!config.current) {
        const state=await query(number);
        timings.query_ms=state.query_ms;
        timings.query_retries=state.query_retries;
        timings.query_methods=state.query_methods;
        timings.query_attempts=state.query_attempts;
        if(state.prefetched!=null) timings.prefetched=state.prefetched;
        if(state.fetch_ms!=null) timings.fetch_ms=state.fetch_ms;
        if(stopped) break;
        if(state.status==='manual_required') {
          await record({...base,status:'manual_required',message:'网站出现人机验证或访问限制，本批已停止'});
          stopped=true; manualRequired=true; break;
        }
        if(state.status!=='ready') {
          await fs.writeFile(path.join(config.runDir,number+'-页面.txt'),state.text,'utf8');
          const deferredStatuses=['query_unavailable','query_page_unrecognized','no_pod_or_timeout'];
          if(deferredStatuses.includes(state.status)) initialized=false;
          const message=state.status==='query_unavailable'?`UPS临时查询失败，已重试${state.query_retries}次仍失败；已记录待补采，继续下一单`:
            deferredStatuses.includes(state.status)?'查询页面未就绪或无法识别，已记录待补采，继续下一单':
            state.status==='not_delivered'?`UPS当前状态：${state.shipment_status}；当前页面未提供签收证明入口，暂缓补采`:
            state.status==='pod_unavailable'?`UPS当前状态：${state.shipment_status}；当前无签收证明入口，暂缓补采`:'UPS明确返回未找到或无效单号';
          await record({...base,status:state.status,timings,message,page_url:await page.url(),page_title:state.title,has_query_input:state.has_query_input,shipment_status:state.shipment_status});
          if(stopped) break;
          completed++; continue;
        }
        if(prefetch) await prefetch.activate(number);
      }
      if(stopped) break;
      const result=await capture(number,timings);
      timings.total_ms=Date.now()-itemStart;
      await record({...base,...result,timings,lane:laneId});
      completed++;
    } catch (error) {
      const message=String(error);
      await record({...base,status:error.manualRequired?'manual_required':'error',message});
      if(error.manualRequired) manualRequired=true;
      // Stop on browser-control errors, timeouts or unexpected failures; no automatic control recovery.
      console.log("浏览器发生错误，已停止本批；请检查页面和日志后重试。");
      stopped=true;
      break;
    }
  }
  }
  await Promise.all(pages.map((p,i)=>lane(p,i+1)));
  const prefetchStats=prefetch ? {fetched:prefetch.fetched,cache_hits:prefetch.hits,requests:prefetch.concurrency} : null;
  if(prefetch) await prefetch.close();
  const elapsed_ms=Date.now()-started;
  await fs.writeFile(path.join(config.runDir,'耗时.json'),JSON.stringify({workers,elapsed_ms,requested:config.numbers.length,stopped,prefetch:prefetchStats},null,2));
  console.log(`本批浏览器总耗时: ${(elapsed_ms/1000).toFixed(1)}秒`);
  if(manualRequired) await task.handOff();
  else if (!stopped) await task.finish({keep:entry?[page.label]:[]});
}
