import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import vm from 'node:vm';

const source = await readFile(new URL('../collection-task.js', import.meta.url), 'utf8');
const firstPage = 'https://www.pzds.com/goodsList/7/6';
const secondPage = `${firstPage}?page=2`;

test('a saved next-page transition survives worker shutdown before tabs.update', async () => {
  const navigations = [];
  const tab = { url: firstPage, status: 'complete' };
  const context = vm.createContext({
    URL,
    getTab: async () => tab,
    ownedDocument: async () => true,
    collectionInterruption: () => null,
    saveTask: async (task) => task,
    chrome: {
      permissions: { contains: async () => true },
      tabs: { update: async (id, { url }) => navigations.push([id, url]) },
    },
  });
  vm.runInContext(source, context);
  const task = {
    tabId: 42,
    pageUrl: firstPage,
    collection: { phase: 'list' },
    listResumeUrl: secondPage,
    step: { type: 'advance', nextUrl: secondPage, previousUrl: firstPage },
    pageDeadline: Date.now() + 15_000,
  };

  const dispatched = await context.runCollectionStep(task);
  assert.equal(dispatched.navigationStarted, true);
  assert.deepEqual(navigations, [[42, secondPage]]);
  assert.equal(await context.runCollectionStep(dispatched), dispatched);
  assert.equal(navigations.length, 1);

  const beforeDispatch = { ...task, navigation: secondPage, navigationStarted: false };
  const recovered = await context.runCollectionStep(beforeDispatch);
  assert.equal(recovered.navigationStarted, true);
  assert.deepEqual(navigations, [[42, secondPage], [42, secondPage]]);
});
