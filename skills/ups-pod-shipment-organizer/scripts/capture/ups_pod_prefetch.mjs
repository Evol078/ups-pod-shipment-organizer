// Cache only unchanged responses obtained from UPS with the current page session.
// Session headers remain in page memory and are never written to logs or files.
export function validResponse(data, number) {
  if(String(data?.statusCode)!=='200' || data.trackDetails?.length!==1) return false;
  const detail=data.trackDetails[0];
  return detail.requestedTrackingNumber===number &&
    (detail.trackingNumber===number || !!detail.errorCode);
}

export function installCache() {
  if(window.__upsPrefetch) return;
  const proto=XMLHttpRequest.prototype;
  const open=proto.open,send=proto.send,set=proto.setRequestHeader;
  const state=window.__upsPrefetch={cache:{},hits:0};
  const isStatus=url=>/^https:\/\/webapis\.ups\.com\/track\/api\/Track\/GetStatus\?/.test(String(url));
  proto.open=function(...args) {
    this.__upsUrl=args[1]; this.__upsHeaders={};
    return open.apply(this,args);
  };
  proto.setRequestHeader=function(key,value) {
    this.__upsHeaders[key]=value;
    return set.call(this,key,value);
  };
  proto.send=function(body) {
    let request;
    try { request=JSON.parse(body); } catch {}
    if(isStatus(this.__upsUrl) && request?.TrackingNumber?.length===1) {
      const number=request.TrackingNumber[0];
      const cached=state.cache[number];
      if(cached && Date.now()-cached.at<120000) {
        delete state.cache[number];
        const data=cached.data,detail=data?.trackDetails?.[0];
        if(String(data?.statusCode)==='200' && data.trackDetails.length===1 &&
           detail.requestedTrackingNumber===number && (detail.trackingNumber===number||detail.errorCode)) {
          const text=JSON.stringify(data),response=JSON.parse(text);
          Object.defineProperties(this,{
            status:{get:()=>200,configurable:true},statusText:{get:()=>'OK',configurable:true},
            readyState:{get:()=>4,configurable:true},responseURL:{get:()=>this.__upsUrl,configurable:true},
            response:{get:()=>this.responseType==='json'?response:text,configurable:true},
            responseText:{get:()=>text,configurable:true}
          });
          this.getAllResponseHeaders=()=> 'content-type: application/json\r\n';
          this.getResponseHeader=name=>name.toLowerCase()==='content-type'?'application/json':null;
          let aborted=false;
          this.abort=()=>{aborted=true;};
          queueMicrotask(()=>{
            if(aborted) return;
            this.dispatchEvent(new Event('readystatechange'));
            this.dispatchEvent(new ProgressEvent('load'));
            this.dispatchEvent(new ProgressEvent('loadend'));
          });
          state.hits++;
          return;
        }
      }
      // Capture the context only from an actual request made by UPS itself.
      state.context={url:this.__upsUrl,headers:{...this.__upsHeaders},body};
    }
    return send.call(this,body);
  };
  state.restore=()=>{proto.open=open;proto.send=send;proto.setRequestHeader=set;delete window.__upsPrefetch;};
}

export class Prefetcher {
  constructor(page,numbers,concurrency=4) {
    this.page=page; this.numbers=numbers; this.concurrency=concurrency;
    this.pending=new Map(); this.cursor=0; this.active=0;
    this.windowSize=concurrency*2; this.ready=false; this.stopped=false;
    this.failure=null; this.hits=0; this.fetched=0; this.scriptId=null;
    this.networkPage=null;
  }
  async install() {
    const result=await this.page.cdp('Page.addScriptToEvaluateOnNewDocument',{source:`(${installCache.toString()})()`});
    this.scriptId=result.identifier;
    await this.page.evaluate(installCache);
  }
  async activate(currentNumber) {
    if(this.ready) return;
    const hasContext=await this.page.evaluate(()=>!!window.__upsPrefetch?.context);
    if(!hasContext) throw Error('未取得UPS正常查询的会话上下文，预取未启动');
    // Keep fetch traffic off the rendering page: ego's DOM calls otherwise wait
    // for that page's outstanding requests, making look-ahead counterproductive.
    const popup=this.page.waitForEvent('popup',{timeout:15000});
    popup.catch(()=>{});
    const expression=`(()=>{const p=window.open('about:blank','ups-pod-network-${Date.now()}');if(!p)throw Error('预取窗口未打开');p.__upsPrefetch={context:JSON.parse(JSON.stringify(window.__upsPrefetch.context))};})()`;
    const opened=await this.page.cdp('Runtime.evaluate',{expression,userGesture:true});
    if(opened.exceptionDetails) throw Error('预取窗口初始化失败');
    this.networkPage=await popup;
    this.ready=true;
    this.cursor=this.numbers.indexOf(currentNumber)+1;
    this.fill();
  }
  fill() {
    while(this.ready && !this.stopped && this.active<this.concurrency &&
          this.pending.size<this.windowSize && this.cursor<this.numbers.length) {
      const number=this.numbers[this.cursor++];
      if(this.pending.has(number)) continue;
      this.active++;
      const promise=this.fetch(number).catch(error=>{
        this.failure=error; this.stopped=true;
        return {error};
      }).finally(()=>{this.active--;this.fill();});
      this.pending.set(number,promise);
    }
  }
  async fetch(number) {
    const result=await this.networkPage.evaluate(async number=>{
      const context=window.__upsPrefetch?.context;
      if(!context) throw Error('UPS会话上下文丢失');
      const body=JSON.parse(context.body); body.TrackingNumber=[number];
      const start=performance.now(),controller=new AbortController();
      const timer=setTimeout(()=>controller.abort(),20000);
      try {
        const response=await fetch(context.url,{method:'POST',headers:context.headers,
          body:JSON.stringify(body),credentials:'include',signal:controller.signal});
        const text=await response.text();
        let data;
        try { data=JSON.parse(text); } catch {}
        const restricted=[401,403,429].includes(response.status) ||
          /access denied|verify (?:that )?you.*human|pardon our interruption|unusual traffic/i.test(text);
        return {number,status:response.status,restricted,data,ms:performance.now()-start};
      } finally { clearTimeout(timer); }
    },number);
    if(result.restricted) {
      const error=Error(`UPS预取出现访问限制（HTTP ${result.status}），已停止新请求`);
      error.manualRequired=true; throw error;
    }
    this.fetched++;
    // Other API errors fall back to the normal UPS UI; never manufacture a POD.
    return result.status===200 && validResponse(result.data,number) ? result : null;
  }
  async apply(page,number) {
    if(!this.ready) return null;
    if(this.failure) throw this.failure;
    this.fill();
    // A lane never races an extra request beyond the bounded look-ahead window.
    if(!this.pending.has(number)) throw Error('预取队列与查询顺序不一致');
    const result=await this.pending.get(number);
    this.pending.delete(number);
    if(result?.error) throw result.error;
    if(this.failure) throw this.failure;
    if(result) {
      await page.evaluate(({number,data})=>{
        if(!window.__upsPrefetch) throw Error('UPS响应缓存未初始化');
        window.__upsPrefetch.cache[number]={data,at:Date.now()};
      },{number,data:result.data});
      this.hits++;
    }
    this.fill();
    return result ? {fetch_ms:Math.round(result.ms),prefetched:true} : {prefetched:false};
  }
  async close() {
    this.stopped=true;
    await Promise.allSettled([...this.pending.values()]);
    if(this.scriptId) await this.page.cdp('Page.removeScriptToEvaluateOnNewDocument',{identifier:this.scriptId});
    await this.page.evaluate(()=>window.__upsPrefetch?.restore());
    if(this.networkPage) await this.networkPage.close();
  }
}
