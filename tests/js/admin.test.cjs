const { test } = require('node:test');
const assert = require('node:assert');
const http = require('node:http');

require('../../twin/static/admin.js');

async function withServer(handler, run) {
  const server = http.createServer(handler);
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const base = `http://127.0.0.1:${server.address().port}`;
  try {
    return await run(base);
  } finally {
    await new Promise(resolve => server.close(resolve));
  }
}

test('非 JSON 的 500 报的是 HTTP 状态码，不是解析错误', async () => {
  await withServer(
    (request, response) => {
      response.writeHead(500, { 'content-type': 'text/html' });
      response.end('<html>gateway down</html>');
    },
    async base => {
      await assert.rejects(Admin.requestJSON(`${base}/status`), /HTTP 500/);
    },
  );
});

test('错误优先使用响应体里的 detail', async () => {
  await withServer(
    (request, response) => {
      response.writeHead(400, { 'content-type': 'application/json' });
      response.end(JSON.stringify({ detail: '任务不存在' }));
    },
    async base => {
      await assert.rejects(Admin.requestJSON(`${base}/tasks/x`), /任务不存在/);
    },
  );
});

test('成功的 JSON 响应直接返回解析后的对象', async () => {
  await withServer(
    (request, response) => {
      response.writeHead(200, { 'content-type': 'application/json' });
      response.end(JSON.stringify({ skills: [{ id: 'a' }] }));
    },
    async base => {
      assert.deepStrictEqual(await Admin.requestJSON(`${base}/skills`), { skills: [{ id: 'a' }] });
    },
  );
});

test('文本响应走 requestText', async () => {
  await withServer(
    (request, response) => {
      response.writeHead(200, { 'content-type': 'text/plain' });
      response.end('纯文本');
    },
    async base => {
      assert.strictEqual(await Admin.requestText(`${base}/preview`), '纯文本');
    },
  );
});

test('requestAny 按 content-type 返回 JSON 或文本', async () => {
  await withServer(
    (request, response) => {
      if (request.url === '/json') {
        response.writeHead(200, { 'content-type': 'application/json' });
        response.end(JSON.stringify({ ok: true }));
        return;
      }
      response.writeHead(200, { 'content-type': 'text/plain' });
      response.end('ok');
    },
    async base => {
      assert.deepStrictEqual(await Admin.requestAny(`${base}/json`), { ok: true });
      assert.strictEqual(await Admin.requestAny(`${base}/text`), 'ok');
    },
  );
});

test('Markdown 渲染先转义原文，脚本不会变成标签', () => {
  const html = Admin.markdown('# 标题\n\n<script>alert(1)</script>');
  assert.match(html, /<h2>标题<\/h2>/);
  assert.ok(!html.includes('<script>'));
  assert.match(html, /&lt;script&gt;/);
});

test('Markdown 只放行 http(s) 链接，javascript: 只留文字', () => {
  const html = Admin.markdown('[点我](javascript:alert(1)) [官网](https://example.com/a?b=1)');
  assert.ok(!html.includes('javascript:'));
  assert.match(html, /<a href="https:\/\/example\.com\/a\?b=1"/);
});

test('Markdown 渲染图片、标题和列表', () => {
  const html = Admin.markdown('## 小节\n\n- 一\n- 二\n\n![](https://pbs.twimg.com/media/a.jpg)');
  assert.match(html, /<h3>小节<\/h3>/);
  assert.match(html, /<li>一<\/li>/);
  assert.match(html, /<img src="https:\/\/pbs\.twimg\.com\/media\/a\.jpg"[^>]*loading="lazy">/);
});

test('Markdown 代码块保留原文且仍然转义', () => {
  const html = Admin.markdown('```\n预算 = 10 * 20\n<b>\n```');
  assert.match(html, /<pre><code>预算 = 10 \* 20\n&lt;b&gt;<\/code><\/pre>/);
});

test('isMarkdown 认标题和图片语法，不误判逐字稿', () => {
  assert.equal(Admin.isMarkdown('## 标题\n正文'), true);
  assert.equal(Admin.isMarkdown('![](https://x.com/a.png)'), true);
  assert.equal(Admin.isMarkdown('[00:01 - 00:09] 这是一段逐字稿'), false);
});
