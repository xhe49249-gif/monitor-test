import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { access, mkdtemp, readFile, realpath, rm } from 'node:fs/promises';
import { basename, dirname, join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

const baseUrl = 'http://127.0.0.1:4173';
const fixtures = fileURLToPath(new URL('fixtures/', import.meta.url));
const chromeCandidates = {
  win32: [join(process.env.ProgramFiles || 'C:\\Program Files', 'Google/Chrome/Application/chrome.exe')],
  darwin: ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'],
  linux: ['/usr/bin/google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser'],
};

async function chromeExecutable() {
  const configured = process.env.PANZHI_CHROME_PATH || process.env.CHROME_PATH;
  if (configured) {
    await access(configured);
    return configured;
  }
  for (const candidate of chromeCandidates[process.platform] || []) {
    try {
      await access(candidate);
      return candidate;
    } catch {
      continue;
    }
  }
  throw Object.assign(new Error('Set PANZHI_CHROME_PATH to a local Chrome or Chromium executable.'), {
    code: 'CHROME_NOT_FOUND',
  });
}

function connectDevTools(browser) {
  const input = browser.stdio[3];
  const output = browser.stdio[4];
  const pending = new Map();
  const events = new Map();
  const subscriptions = new Map();
  let nextId = 0;
  let buffered = '';
  let terminalError;

  function stop(error) {
    terminalError = error;
    for (const waiter of [...pending.values(), ...events.values()]) waiter.settle(error);
  }

  browser.on('error', stop);
  browser.on('exit', (code, signal) => stop(new Error(`Chrome exited (${code ?? signal}).`)));
  input.on('error', stop);
  output.on('error', stop);
  output.setEncoding('utf8');
  output.on('data', (chunk) => {
    buffered += chunk;
    const messages = buffered.split('\0');
    buffered = messages.pop();
    for (const part of messages) {
      const message = JSON.parse(part);
      const eventKey = `${message.sessionId}:${message.method}`;
      const waiter = pending.get(message.id) || events.get(eventKey);
      waiter?.settle(message.error && new Error(message.error.message), message.result ?? message.params);
      subscriptions.get(eventKey)?.(message.params);
    }
  });

  function waitFor(map, key) {
    if (terminalError) return Promise.reject(terminalError);
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => map.get(key)?.settle(new Error(`Chrome DevTools timeout (${key}).`)), 10_000);
      map.set(key, {
        settle(error, value) {
          clearTimeout(timer);
          map.delete(key);
          if (error) reject(error);
          else resolve(value);
        },
      });
    });
  }

  return {
    send(method, params = {}, sessionId) {
      const id = ++nextId;
      const reply = waitFor(pending, id);
      if (!terminalError) input.write(`${JSON.stringify({ id, method, params, sessionId })}\0`);
      return reply;
    },
    waitForEvent(name, sessionId) { return waitFor(events, `${sessionId}:${name}`); },
    onEvent(name, sessionId, listener) { subscriptions.set(`${sessionId}:${name}`, listener); },
  };
}

async function fulfillFixture(session, event) {
  const url = new URL(event.request.url);
  const asset = url.pathname.match(/^\/tests\/fixtures\/([\w-]+\.(html|png|svg))$/);
  const mime = { html: 'text/html; charset=utf-8', png: 'image/png', svg: 'image/svg+xml' };
  if (url.origin === baseUrl && asset) {
    try {
      const body = await readFile(join(fixtures, asset[1]));
      await session.send('Fetch.fulfillRequest', {
        requestId: event.requestId, responseCode: 200, body: body.toString('base64'),
        responseHeaders: [{ name: 'Content-Type', value: mime[asset[2]] }],
      });
      return;
    } catch (error) {
      if (error.code !== 'ENOENT') throw error;
    }
  }
  await session.send('Fetch.failRequest', { requestId: event.requestId, errorReason: 'BlockedByClient' });
}

export async function openFixtureBrowser({ extensionDirectory } = {}) {
  const executable = await chromeExecutable();
  const workspace = await realpath(fileURLToPath(new URL('../../', import.meta.url)));
  const profile = await mkdtemp(join(workspace, '.panzhi-b1-browser-'));
  const args = [
    '--headless', '--disable-gpu', '--disable-background-networking', '--disable-component-update',
    '--disable-sync', '--no-first-run', '--no-default-browser-check',
    '--host-resolver-rules=MAP * ~NOTFOUND', '--proxy-server=http://127.0.0.1:1',
    '--remote-debugging-pipe', `--user-data-dir=${profile}`, 'about:blank',
  ];
  if (process.env.PANZHI_TEST_NO_SANDBOX === '1') args.unshift('--no-sandbox');
  if (extensionDirectory) args.unshift('--enable-unsafe-extension-debugging');
  const browser = spawn(executable, args, { stdio: ['ignore', 'ignore', 'ignore', 'pipe', 'pipe'], windowsHide: true });
  const devTools = connectDevTools(browser);

  async function close() {
    if (browser.pid && browser.exitCode === null && browser.signalCode === null) {
      const exited = once(browser, 'exit');
      devTools.send('Browser.close').catch(() => {});
      await Promise.race([exited, delay(3000, undefined, { ref: false })]);
      if (browser.exitCode === null && browser.signalCode === null) {
        browser.kill();
        await exited;
      }
    }
    if (dirname(profile) === workspace && basename(profile).startsWith('.panzhi-b1-browser-')) {
      await rm(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
    }
  }

  try {
    const { targetInfos } = await devTools.send('Target.getTargets');
    const tab = targetInfos.find((item) => item.type === 'page');
    const { sessionId } = await devTools.send('Target.attachToTarget', { targetId: tab.targetId, flatten: true });
    const session = {
      send(method, params) { return devTools.send(method, params, sessionId); },
      waitForEvent(name) { return devTools.waitForEvent(name, sessionId); },
    };
    await session.send('Page.enable');
    await session.send('Fetch.enable');
    let interceptionError;
    devTools.onEvent('Fetch.requestPaused', sessionId, (event) => {
      fulfillFixture(session, event).catch((error) => { interceptionError = error; });
    });

    async function evaluateScript(expression, scriptSessionId, userGesture = false) {
      const result = await devTools.send('Runtime.evaluate', {
        expression, awaitPromise: true, returnByValue: true, userGesture,
      }, scriptSessionId);
      if (result.exceptionDetails) {
        throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
      }
      return result.result.value;
    }

    let navigationCount = 0;
    async function evaluate(url, expression) {
      const fixture = new URL(url);
      if (fixture.origin !== baseUrl) throw new Error('Only loopback fixture pages can be opened.');
      fixture.searchParams.set('test', String(++navigationCount));
      const [navigation] = await Promise.all([
        session.send('Page.navigate', { url: fixture.href }),
        session.waitForEvent('Page.loadEventFired'),
      ]).catch((error) => { throw interceptionError || error; });
      if (navigation.errorText) throw new Error(navigation.errorText);
      return evaluateScript(expression, sessionId);
    }

    async function openExtensionPopup() {
      const { id } = await devTools.send('Extensions.loadUnpacked', { path: extensionDirectory });
      const tabs = await devTools.send('Target.getTargets', { filter: [{ type: 'tab' }] });
      const activeTab = tabs.targetInfos.find((target) => target.url.startsWith(`${baseUrl}/`));
      if (!activeTab) throw new Error('Open a fixture before invoking the extension action.');
      await devTools.send('Extensions.triggerAction', { id, targetId: activeTab.targetId });
      for (let attempt = 0; attempt < 50; attempt += 1) {
        const targets = await devTools.send('Target.getTargets', { filter: [{}] });
        const popup = targets.targetInfos.find((target) => target.url === `chrome-extension://${id}/popup.html`);
        if (popup) {
          const attached = await devTools.send('Target.attachToTarget', { targetId: popup.targetId, flatten: true });
          async function download(filename, click) {
            if (!/^[\w-]+\.json$/.test(filename)) throw new Error('Expected a local JSON download name.');
            const downloadPath = join(profile, 'downloads');
            await devTools.send('Browser.setDownloadBehavior', { behavior: 'allow', downloadPath });
            await evaluateScript(click, attached.sessionId, true);
            for (let attempt = 0; attempt < 50; attempt += 1) {
              try {
                return await readFile(join(downloadPath, filename), 'utf8');
              } catch (error) {
                if (error.code !== 'ENOENT') throw error;
              }
              await delay(100);
            }
            throw new Error(`Chrome did not save ${filename} to the test directory.`);
          }
          return { evaluate(expression) { return evaluateScript(expression, attached.sessionId); }, download };
        }
        await delay(100);
      }
      throw new Error('Chrome did not open the extension action popup.');
    }

    return { baseUrl, evaluate, close, ...(extensionDirectory && { openExtensionPopup }) };
  } catch (error) {
    await close();
    throw error;
  }
}
