# -*- coding: utf-8 -*-
'''
SynapseAgent HTTP 客户端
========================
封装 http://127.0.0.1:56700/cnmd 的 ping / ask / answer 调用。

接口协议 (见 README_for_addon.md):
  ping   -> {"status": 0, "response": ""}
  ask    -> {"status": 1, "response": ""}
  answer -> {"status": 0/1, "response": "文本"}
     type=rp : 拉取一条回复 (会更新消息队列)
     type=rl : 拉取全部记录 (不改队列)

  status: 0 表示 Agent 不在回答循环中(闲置), 1 表示仍在作答/有未读信息

用法:
    import synapse_client
    c = synapse_client.SynapseClient()
    c.set_prompt('#bot prompt PROMPTOVERWRITE <提示词全文>')       # 覆写人设
    c.ask('你好')                          # 发送消息
    status, resp = c.answer_rp()           # 拉取回复
    text = synapse_client.strip_tool_call(resp)   # 去掉指令标签
'''
import json
import re
import threading
import uuid

import requests

DEFAULT_URL = 'http://127.0.0.1:56700/cnmd'
#: 本进程的随机设备标识：插件启动时生成一次，进程退出即失效。
#: 服务端据此把「谁能取走哪条回复」限定在发起方，避免多插件互抢内容。
DEVICE_ID = 'live2d-' + uuid.uuid4().hex[:12]
DEFAULT_HEADERS = {'Content-Type': 'application/json; charset=utf-8',
                   'X-Device-Id': DEVICE_ID}
DEFAULT_TIMEOUT = 15

# 用拼接方式构造标签正则, 避免源码中出现字面量标签
_TAG_OPEN = '<' + 'tool_call>'
_TAG_CLOSE = '<' + '/tool_call>'
_TOOL_CALL_RE = re.compile(re.escape(_TAG_OPEN) + r'(.*?)' +
                           re.escape(_TAG_CLOSE), re.DOTALL)


def strip_tool_call(text):
    """去掉指令标签, 返回纯文本"""
    if not text:
        return ''
    return _TOOL_CALL_RE.sub('', text).strip()


def parse_tool_calls(text):
    """提取全部指令标签中的内容"""
    if not text:
        return []
    return [m.group(1).strip() for m in _TOOL_CALL_RE.finditer(text)]


class SynapseClient:
    def __init__(self, url=DEFAULT_URL, timeout=DEFAULT_TIMEOUT):
        self.url = url
        self.timeout = timeout
        self._lock = threading.Lock()

    def _post(self, body):
        with self._lock:
            resp = requests.post(
                self.url,
                data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
                headers=DEFAULT_HEADERS,
                timeout=self.timeout,
            )
            resp.raise_for_status()
            try:
                return resp.json()
            except ValueError:
                return resp.text

    @staticmethod
    def _parse(reply):
        """兼容 {status, response} 与 {ok, result:{response}} 两种返回结构"""
        status, response = 0, ''
        if isinstance(reply, dict):
            if 'response' in reply:
                status = reply.get('status', 0)
                response = reply.get('response', '') or ''
            elif isinstance(reply.get('result'), dict):
                status = 0 if reply.get('ok') else 1
                response = reply['result'].get('response', '') or ''
        elif isinstance(reply, str):
            response = reply
        return status, response

    def ping(self):
        """连通性测试"""
        return self._post({'method': 'ping'})

    def ask(self, content):
        """向 Agent 发送消息"""
        return self._post({'method': 'ask', 'params': {'content': content}})

    @staticmethod
    def _body(reply):
        """剥掉 {ok, result:{...}} 包装，取出业务字段所在字典。"""
        if isinstance(reply, dict):
            result = reply.get('result')
            if isinstance(result, dict):
                return result
            return reply
        return {}

    def ask_ts(self, content):
        """发送消息并返回该轮对话的 ts；失败返回空串。

        旧版后端不返回 ts，此时得到空串，调用方跳过轮询即可。
        """
        try:
            body = self._body(self.ask(content))
        except Exception:
            return ''
        ts = body.get('ts')
        return str(ts) if ts else ''

    def answer_by_ts(self, ts):
        """按时间戳取该世代的下一段输出。

        @returns: 字段恒存在的字典
            text    本段文本（可能为空）
            state   queued / running / done / expired / foreign / unknown
            status  1=该世代仍在进行，0=已结束
            empty   本段是否没有内容
            current 后端当前活跃的 ts
            ok      本次请求是否连上后端
        """
        info = {'text': '', 'state': 'unknown', 'status': 0,
                'empty': True, 'current': '', 'ok': False}
        try:
            body = self._body(self._post(
                {'method': 'answer_by_ts', 'params': {'ts': ts}}))
        except Exception:
            return info
        if not body:
            return info
        try:
            status = int(body.get('status') or 0)
        except (TypeError, ValueError):
            status = 0
        text = body.get('response')
        if text is None:
            text = ''
        elif not isinstance(text, str):
            text = str(text)
        current = body.get('current')
        info.update({
            'text': text,
            'state': str(body.get('state') or 'unknown'),
            'status': status,
            'empty': bool(body.get('empty', not text)),
            'current': '' if current is None else str(current),
            'ok': True,
        })
        return info

    def answer_rp(self):
        """拉取一条回复并更新队列, 返回 (status, response)"""
        return self._parse(
            self._post({'method': 'answer', 'params': {'type': 'rp'}}))

    def answer_rl(self):
        """拉取全部记录(不改队列), 返回 (status, response)"""
        return self._parse(
            self._post({'method': 'answer', 'params': {'type': 'rl'}}))

    def set_prompt(self, prompt):
        """发送提示词覆写指令: '#bot prompt PROMPTOVERWRITE <提示词全文>'"""
        return self.ask(prompt)