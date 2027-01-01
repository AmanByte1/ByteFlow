"""Model-neutral planner transport; no tool execution or credential persistence.

Supports native local Ollama, Chat Completions APIs, and Anthropic Messages.
The caller must choose and authorize remote data transfer before construction.
"""
from __future__ import annotations

import json
import os
import re
from urllib.parse import urlsplit
from urllib.request import Request,build_opener,ProxyHandler,HTTPRedirectHandler
from urllib.error import HTTPError,URLError
from ..diagnostics import installed_model

MAX_RESPONSE=2*1024*1024
MAX_PROMPT=64*1024
PRESETS={
    "openai":("https://api.openai.com/v1","OPENAI_API_KEY","openai"),
    "nvidia":("https://integrate.api.nvidia.com/v1","NVIDIA_API_KEY","openai"),
    "gemini":("https://generativelanguage.googleapis.com/v1beta/openai","GEMINI_API_KEY","openai"),
    "anthropic":("https://api.anthropic.com/v1","ANTHROPIC_API_KEY","anthropic"),
    "compatible":(None,"BYTEFLOW_API_KEY","openai"),
}
PROVIDERS=("ollama",*PRESETS)

class AutomationModelError(RuntimeError): pass

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None

def validated_base(value, *, local=False):
    if not isinstance(value,str) or len(value)>1000 or any(ord(c)<=32 or c=="\\" for c in value):
        raise AutomationModelError("Specify a valid model endpoint.")
    if "://" not in value and local: value="http://"+value
    try:
        parsed=urlsplit(value)
        port=parsed.port
        loopback=parsed.hostname in {"localhost","127.0.0.1","::1"}
        if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError
        if local and (not loopback or parsed.scheme!="http" or parsed.path not in ("","/")):
            raise ValueError
        if not local and (parsed.scheme!="https" and not (loopback and parsed.scheme=="http")):
            raise ValueError
        if any(x in parsed.path.lower() for x in ("..","%2e","%2f","%5c")): raise ValueError
        if any(ord(c)<33 for c in parsed.netloc): raise ValueError
        return value.rstrip("/")
    except ValueError:
        raise AutomationModelError("Model endpoint must use HTTPS or explicit local loopback HTTP, without credentials or query strings.") from None

def model_id(value):
    if not isinstance(value,str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:@+-]{0,199}",value):
        raise AutomationModelError("Specify a valid model ID, for example --model llama3.")
    return value

class AutomationModel:
    supports_choice=True
    def __init__(self, provider="ollama",model=None,*,base_url=None,allow_remote=False,transport=None,timeout=90):
        if provider not in PROVIDERS: raise AutomationModelError("Unknown automation provider.")
        if not 1<=timeout<=300: raise AutomationModelError("Invalid model timeout.")
        self.provider=provider;self.timeout=timeout;self._key=""
        # Avoid ambient proxies/redirects moving private prompts or API keys.
        self._transport=transport or build_opener(ProxyHandler({}),NoRedirect()).open
        if provider=="ollama":
            if base_url: raise AutomationModelError("Set OLLAMA_HOST for a local model.")
            self.base=validated_base(os.environ.get("OLLAMA_HOST","http://127.0.0.1:11434"),local=True)
            self.protocol="ollama"
            self.model=model_id(model or "llama3")
        else:
            if not allow_remote:
                raise AutomationModelError("Explicit approval is required to send the task goal and public-page text to a remote API.")
            default,key_env,self.protocol=PRESETS[provider]
            if base_url and provider!="compatible":
                raise AutomationModelError("Use the compatible provider for a customized API endpoint.")
            self.base=validated_base(base_url or default or os.environ.get("BYTEFLOW_API_BASE"))
            self.model=model_id(model or (os.environ.get("NVIDIA_MODEL") if provider=="nvidia" else None))
            key=os.environ.get(key_env,"").strip()
            if not key or len(key)>4096 or any(ord(c)<33 for c in key):
                raise AutomationModelError(f"Configure {key_env} in your environment.")
            self._key=key

    def _request(self,path,payload=None):
        headers={"Accept":"application/json"}
        if payload is not None: headers["Content-Type"]="application/json"
        if self._key:
            if self.protocol=="anthropic":
                headers.update({"x-api-key":self._key,"anthropic-version":"2023-06-01"})
            else: headers["Authorization"]="Bearer "+self._key
        data=None if payload is None else json.dumps(payload,ensure_ascii=False).encode("utf-8")
        req=Request(self.base+path,data=data,headers=headers,method="POST" if data is not None else "GET")
        try:
            with self._transport(req,timeout=self.timeout) as res:
                raw=res.read(MAX_RESPONSE+1)
            if len(raw)>MAX_RESPONSE: raise AutomationModelError("Model response exceeded its size limit.")
            result=json.loads(raw)
            if not isinstance(result,dict): raise ValueError
            return result
        except HTTPError as e:
            raise AutomationModelError(f"Model endpoint returned HTTP {e.code}; check configuration, access and limits.") from None
        except (URLError,TimeoutError,OSError):
            raise AutomationModelError("Model endpoint could not be reached or timed out.") from None
        except (ValueError,TypeError):
            raise AutomationModelError("Model endpoint returned invalid JSON.") from None

    def prepare(self):
        if self.protocol!="ollama": return self
        response=self._request("/api/tags")
        rows=response.get("models")
        if not isinstance(rows,list): raise AutomationModelError("Local model listing is invalid.")
        available=[]
        for row in rows:
            if not isinstance(row,dict): continue
            name=row.get("model") or row.get("name")
            if not isinstance(name,str) or not name: continue
            # Cloud-backed models may be advertised by the local Ollama server.
            if row.get("remote_host") or row.get("remote_model") or row.get("cloud") or re.search(r"[-:]cloud(?:$|[:/-])",name,re.I): continue
            if not row.get("digest") or not isinstance(row.get("size"),int) or row.get("size")<=0: continue
            available.append(name)
        matched=installed_model(self.model,available)
        if not matched: raise AutomationModelError("Selected model is not a verified locally installed Ollama model.")
        self.model=matched
        return self

    def generate(self,prompt,*,schema=None):
        if not isinstance(prompt,str) or not prompt.strip() or len(prompt.encode("utf-8"))>MAX_PROMPT:
            raise AutomationModelError("Planner prompt is empty or exceeds its size limit.")
        payload={"model":self.model,"messages":[{"role":"user","content":prompt}],"stream":False}
        try:
            if self.protocol=="ollama":
                payload.update({"format":schema or "json","options":{"num_predict":256,"temperature":0}})
                result=self._request("/api/chat",payload)
                content=result["message"]["content"]
            elif self.protocol=="anthropic":
                payload.update({"max_tokens":512})
                result=self._request("/messages",payload)
                content="".join(x["text"] for x in result["content"] if x.get("type")=="text")
            else:
                # Plain messages support more compatible servers than mandatory
                # native tool calling, schema mode or provider-specific options.
                payload["max_completion_tokens" if self.provider=="openai" else "max_tokens"]=512
                result=self._request("/chat/completions",payload)
                content=result["choices"][0]["message"]["content"]
            if not isinstance(content,str) or not content.strip() or len(content)>6000:
                raise ValueError
            return content.replace(self._key,"[REDACTED]") if self._key else content
        except (ValueError,TypeError,KeyError,IndexError,AttributeError):
            raise AutomationModelError("Model returned no usable text proposal.") from None

    def dialogue(self,messages,system):
        """Plain role-separated conversation; no tools or JSON mode."""
        if not isinstance(system,str) or not isinstance(messages,list) or not messages:
            raise AutomationModelError("Invalid conversation.")
        if any(not isinstance(x,dict) or set(x)!={"role","content"} or x["role"] not in {"user","assistant"} or not isinstance(x["content"],str) for x in messages):
            raise AutomationModelError("Invalid conversation turns.")
        if len(json.dumps([system,messages],ensure_ascii=False).encode("utf-8"))>MAX_PROMPT:
            raise AutomationModelError("Conversation exceeds its size limit.")
        payload={"model":self.model,"messages":[{"role":"system","content":system},*messages],"stream":False}
        try:
            if self.protocol=="ollama":
                payload["options"]={"num_predict":768,"temperature":0.5}
                content=self._request("/api/chat",payload)["message"]["content"]
            elif self.protocol=="anthropic":
                payload.update({"system":system,"messages":messages,"max_tokens":768})
                content="".join(x["text"] for x in self._request("/messages",payload)["content"] if x.get("type")=="text")
            else:
                payload["max_completion_tokens" if self.provider=="openai" else "max_tokens"]=768
                content=self._request("/chat/completions",payload)["choices"][0]["message"]["content"]
            if not isinstance(content,str) or not content.strip() or len(content)>6000:
                raise ValueError
            return content.replace(self._key,"[REDACTED]") if self._key else content
        except (ValueError,TypeError,KeyError,IndexError,AttributeError):
            raise AutomationModelError("Model returned no usable dialogue.") from None

    def choose(self,prompt,schema):
        return self.generate(prompt,schema=schema)

    def __repr__(self):
        return f"AutomationModel(provider={self.provider!r},model={self.model!r})"
