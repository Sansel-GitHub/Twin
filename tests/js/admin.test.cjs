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
