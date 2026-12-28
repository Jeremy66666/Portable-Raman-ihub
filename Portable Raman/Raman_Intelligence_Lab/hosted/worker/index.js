// Static templates are bundled by scripts/build.mjs. Private research files live only in R2.
const encoder = new TextEncoder();
const lifetime = 4*60*60;
const cookieName = "__Host-ril";
const b64 = a => btoa(String.fromCharCode(...new Uint8Array(a))).replaceAll("+","-").replaceAll("/","_").replaceAll("=","");
const random = n => b64(crypto.getRandomValues(new Uint8Array(n)));
const baseHeaders = {
  "Cache-Control":"private, no-store, max-age=0",
  "X-Content-Type-Options":"nosniff",
  "X-Frame-Options":"DENY",
  "Referrer-Policy":"same-origin",
  "X-Robots-Tag":"noindex, nofollow, noarchive",
  "Cross-Origin-Resource-Policy":"same-origin",
  "Content-Security-Policy":"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'"
};
const types={html:"text/html; charset=utf-8",css:"text/css; charset=utf-8",js:"text/javascript; charset=utf-8",svg:"image/svg+xml",bin:"application/octet-stream",json:"application/json; charset=utf-8",txt:"text/plain; charset=utf-8"};
const send=(body,status=200,type="txt",more={})=>new Response(body,{status,headers:{...baseHeaders,"Content-Type":types[type],...more}});
const redirect=(path,extra={})=>send(null,303,"txt",{Location:path,...extra});
const login=(message="",status=200)=>send(loginTemplate.replace("<!--ERROR-->",message),status,"html");
const formatCookie=(value,age)=>cookieName+"="+value+"; Max-Age="+age+"; Path=/; Secure; HttpOnly; SameSite=Lax";
const reject=()=>send("Access denied.",403);
const missing=()=>send("Not found.",404);
function secretKey(env){
 if(!env.LAB_SIGNING_KEY || env.LAB_SIGNING_KEY.length<48) throw Error("Missing site secret");
 return crypto.subtle.importKey("raw",encoder.encode(env.LAB_SIGNING_KEY),{name:"HMAC",hash:"SHA-256"},false,["sign","verify"]);
}
async function sign(key,s){return crypto.subtle.sign("HMAC",key,encoder.encode(s))}
async function matches(key,a,b){
 const tag=await sign(key,"compare:"+a);
 return crypto.subtle.verify("HMAC",key,tag,encoder.encode("compare:"+b));
}
// Only the viewer password verifier is configured.
function viewerVersion(env){
 const verifier=env.LAB_VIEWER_VERIFIER;
 if(!/^[a-f0-9]{64}$/.test(verifier||""))throw Error("Viewer access unavailable");
 return verifier;
}
async function verifyViewer(key,env,user,secret){
 const viewerName=env.LAB_VIEWER_USERNAME;
 if(!viewerName||!secret)return false;
 const hash=await crypto.subtle.digest("SHA-256",encoder.encode(secret));
 const actual=Array.from(new Uint8Array(hash),b=>b.toString(16).padStart(2,"0")).join("");
 return matches(key,JSON.stringify([user,actual]),JSON.stringify([viewerName,viewerVersion(env)]));
}
function cookie(req){
 return (req.headers.get("Cookie")||"").split(";").map(v=>v.trim()).find(v=>v.startsWith(cookieName+"="))?.slice(cookieName.length+1)||"";
}
async function checkedSession(req,env,key){
 const token=cookie(req);
 if(!/^[A-Za-z0-9_-]{32}\.\d{10}\.[A-Za-z0-9_-]{43}$/.test(token))return null;
 const [id,exp,tag]=token.split(".");
 const now=Math.floor(Date.now()/1000);
 if(+exp<=now||+exp>now+lifetime+10)return null;
 const content="viewer-session:"+viewerVersion(env)+":"+id+"."+exp;
 if(!await matches(key,tag,b64(await sign(key,content))))return null;
 if(await env.BUCKET.head("auth/revoked/"+id))return null;
 return id;
}
async function posted(req){
 if(req.headers.get("Content-Type")?.split(";")[0]!=="application/x-www-form-urlencoded"||
    !req.body||Number(req.headers.get("Content-Length")||0)>1024)return null;
 const reader=req.body.getReader(),bytes=new Uint8Array(1024);let used=0;
 for(;;){
  const {done,value}=await reader.read();
  if(done)break;
  if(value.length+used>bytes.length){await reader.cancel();return null}
  bytes.set(value,used);used+=value.length;
 }
 return new URLSearchParams(new TextDecoder().decode(bytes.subarray(0,used)));
}
async function authenticate(req,env,key){
 const form=await posted(req);
 if(!form)return reject();
 const user=(form.get("username")||"").trim(),secret=form.get("password")||"";
 const source=req.headers.get("CF-Connecting-IP")||"shared";
 const bucket="auth/limits/"+b64(await sign(key,"attempts:"+source)).slice(0,32);
 const prev=await env.BUCKET.get(bucket);
 const now=Math.floor(Date.now()/1000);
 let limit=prev?await prev.json():null;
 if(!limit||limit.until<=now)limit={until:now+300,failed:0};
 if(limit.failed>=10)return login("Too many sign-in attempts. Try again in five minutes.",429);
 const correct=await verifyViewer(key,env,user,secret);
 if(!correct){
  ++limit.failed;
  const saved=await env.BUCKET.put(bucket,JSON.stringify(limit),{onlyIf:prev?{etagMatches:prev.etag}:{etagDoesNotMatch:"*"}});
  return saved?login("Incorrect username or password.",401):login("Please try again shortly.",429);
 }
 if(prev)await env.BUCKET.delete(bucket);
 const payload=random(24)+"."+(now+lifetime);
 const token=payload+"."+b64(await sign(key,"viewer-session:"+viewerVersion(env)+":"+payload));
 return redirect("/",{"Set-Cookie":formatCookie(token,lifetime)});
}
async function route(req,env){
 const {pathname:path,origin}=new URL(req.url);
 const method=req.method;
 const key=await secretKey(env);
 if(!["GET","HEAD","POST"].includes(method))return send("Method not allowed.",405);
 if(method==="POST" && (req.headers.get("Origin")!==origin||!["same-origin",null].includes(req.headers.get("Sec-Fetch-Site"))))return reject();
 if(path==="/access")return method==="POST"?missing():redirect("/");
 if(path==="/login")return method==="POST"?authenticate(req,env,key):login();
 if(path==="/logout"&&method==="POST"){
  const id=await checkedSession(req,env,key);
  if(id)await env.BUCKET.put("auth/revoked/"+id,"1");
  return redirect("/login",{"Set-Cookie":formatCookie("",0),"Clear-Site-Data":'"cache", "storage"'});
 }
 if(method==="POST")return missing();
 if(!await checkedSession(req,env,key))return path==="/"||path==="/index.html"?redirect("/login"):send("Sign in required.",401);
 const file=path==="/"?"/index.html":path;
 if(Object.hasOwn(ui,file))return send(ui[file],200,types[file.split(".").at(-1)]?file.split(".").at(-1):"txt");
 if(!/^\/(?:data\/(?:catalog\.json|[A-Za-z0-9_]+\.bin)|records\/(?:[a-f0-9]{32}|history|reference|runs)\.json)$/.test(file))return missing();
 const obj=await env.BUCKET.get("lab/v1"+file);
 if(!obj)return missing();
 return send(obj.body,200,file.endsWith(".bin")?"bin":"json");
}
export default {async fetch(req,env){
 try{
  const r=await route(req,env);
  return req.method==="HEAD"?new Response(null,{status:r.status,headers:r.headers}):r;
 }catch{return send("This request could not be completed. Please try again.",503)}
}};
