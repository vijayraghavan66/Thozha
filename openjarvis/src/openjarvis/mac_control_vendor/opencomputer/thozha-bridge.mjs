import {createComputer} from './src/computer.mjs';
import {matchesSelector, selectUnique, validSelector} from './thozha-selectors.mjs';
import {requireWindowScope} from './thozha-window-guard.mjs';

const request = JSON.parse(await new Promise((resolve, reject) => {
  let data = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', chunk => { data += chunk; if (data.length > 128 * 1024) reject(new Error('request too large')); });
  process.stdin.on('end', () => resolve(data));
}));
const {operation, args = {}, nativePath} = request;
const app = args.app;
const startedAt = Date.now();
const configuredApps = (process.env.THOZHA_MAC_CONTROL_ALLOWED_APPS ?? '').split(',').map(value => value.trim()).filter(Boolean);
const computer = createComputer({apps: app ? [app] : configuredApps, overlay: false, agent: 'Thozha', executable: nativePath, timeoutMs: 15000});
const assertionMatches = (nodes, assertion) => {
  const found = (nodes ?? []).filter(node => matchesSelector(node, assertion.selector));
  const exists = assertion.exists !== false;
  let valueMatched;
  if (exists && assertion.valueContains !== undefined) {
    valueMatched = found.length === 1 && String(found[0].value ?? '').toLocaleLowerCase().includes(assertion.valueContains.toLocaleLowerCase());
  }
  const matched = exists
    ? found.length === 1 && (valueMatched === undefined || valueMatched)
    : found.length === 0;
  const node = found.length === 1 ? found[0] : null;
  const editableRoles = new Set(['AXTextField', 'AXTextArea', 'AXSecureTextField', 'AXComboBox', 'AXSearchField']);
  const rawValue = node ? String(node.value ?? node.title ?? node.label ?? '') : '';
  const evidenceValue = node && editableRoles.has(String(node.role))
    ? '[editable value omitted]'
    : /^[A-Za-z][A-Za-z0-9 :.,#_-]{0,80}$/.test(rawValue) && !/password|passcode|secret|token|one[- ]time|\bOTP\b|api[_ -]?key|upi|payment/i.test(rawValue)
      ? rawValue
      : '[value omitted]';
  return {
    matched,
    evidence: {
      selector: assertion.selector,
      exists: found.length === 1,
      matches: found.length,
      ...(valueMatched === undefined ? {} : {valueMatched}),
      ...(node ? {observedValue: evidenceValue} : {}),
    },
  };
};
try {
  let result;
  if (operation === 'status') {
    result = await computer.request('status');
    const allowed = (process.env.THOZHA_MAC_CONTROL_ALLOWED_APPS ?? '').split(',').filter(Boolean);
    if (!allowed.includes(result.frontmostApp)) result.frontmostApp = 'not in authorized app list';
    result.allowedApps = (result.allowedApps ?? []).filter(bundle => allowed.includes(bundle));
  } else if (operation === 'apps') {
    result = await computer.request('apps');
    result.apps = (result.apps ?? []).filter(item => item.allowed === true);
  } else if (operation === 'browser') {
    if (typeof args.url !== 'string' || !/^https?:\/\//i.test(args.url) || /[\r\n]/.test(args.url)) throw new Error('a credential-free http(s) URL is required');
    const opened = await computer.request('open', {app: 'agent-browser', url: args.url});
    result = {
      opened: opened.opened === true,
      frontmostUnchanged: opened.frontmostUnchanged === true,
      focusChanged: opened.focusChanged === true,
      focusRestored: opened.focusRestored === true,
      elapsedMs: Date.now() - startedAt,
    };
  } else if (operation === 'open_project') {
    if (typeof app !== 'string' || typeof args.url !== 'string' || !args.url.startsWith('file:///')) throw new Error('a scoped local project URL is required');
    const opened = await computer.request('open', {app, url: args.url, foregroundAuthorized: true});
    result = {
      opened: opened.opened === true,
      app,
      pid: opened.pid,
      foregroundActive: opened.foregroundActive === true,
      foregroundChanged: opened.foregroundChanged === true,
      userInterrupted: opened.userInterrupted === true,
      keyboardFocusVerified: opened.keyboardFocusVerified === true,
      keyboardFocusUnchanged: opened.keyboardFocusUnchanged ?? null,
      elapsedMs: Date.now() - startedAt,
    };
  } else if (operation === 'finder_file') {
    if (!['open', 'reveal'].includes(args.mode) || typeof args.path !== 'string' || !Array.isArray(args.authorizedRoots)) throw new Error('a scoped Finder file request is required');
    const nativeMethod = args.mode === 'open' ? 'openFile' : 'revealFile';
    result = await computer.request(nativeMethod, {
      path: args.path,
      authorizedRoots: args.authorizedRoots,
      foregroundAuthorized: true,
    });
  } else if (operation === 'observe') {
    if (typeof app !== 'string') throw new Error('app bundle identifier is required');
    result = requireWindowScope(await computer.request('observe', {app, ...(args.pid ? {pid: args.pid} : {}), ...(args.windowTitle ? {windowTitle: args.windowTitle} : {}), budgetMs: 5000, limit: 1500}));
    if (result.frontmostApp && !configuredApps.includes(result.frontmostApp)) result.frontmostApp = 'not in authorized app list';
  } else if (operation === 'action') {
    if (typeof app !== 'string' || !['launch', 'click', 'type_text', 'press_key'].includes(args.action)) throw new Error('invalid action or app');
    if (args.action === 'launch') {
      const opened = await computer.request('open', {
        app,
        ...(args.interactionMode === 'non_interrupting' ? {nonInterrupting: true} : {}),
        ...(args.interactionMode === 'foreground' ? {foregroundAuthorized: true} : {}),
        ...(args.restartExisting === true ? {restartExisting: true} : {}),
        ...(typeof args.url === 'string' ? {url: args.url} : {}),
      });
      const frontmostUnchanged = opened.frontmostUnchanged === true;
      const keyboardFocusUnchanged = opened.keyboardFocusUnchanged === true;
      const nonInterruptingVerified = args.interactionMode !== 'non_interrupting' || (
        opened.backgroundOnly === true && frontmostUnchanged && keyboardFocusUnchanged
      );
      const running = args.interactionMode === 'non_interrupting' ? opened.opened === true : (await computer.request('apps')).apps?.some(item => item.bundleId === app && item.allowed === true) === true;
      const foregroundVerified = args.interactionMode !== 'foreground' || opened.foregroundActive === true;
      result = {dispatched: true, app, verified: running && nonInterruptingVerified && foregroundVerified && opened.userInterrupted !== true, elapsedMs: Date.now() - startedAt, verification: running ? 'allowlisted application launch returned a running process' : 'application was not found in the running app list', interactionMode: args.interactionMode, restarted: opened.restarted === true, frontmostUnchanged, keyboardFocusUnchanged, keyboardFocusVerified: opened.keyboardFocusVerified === true, foregroundChanged: opened.foregroundChanged === true, foregroundActive: opened.foregroundActive === true, foregroundActiveAfter: opened.foregroundActive === true, userInterrupted: opened.userInterrupted === true, foregroundUserInterrupted: opened.userInterrupted === true, spaceStateVerified: false, nonInterruptingVerified};
    } else {
      if (!validSelector(args.selector) || !validSelector(args.precondition?.selector) || !validSelector(args.expected?.selector)) throw new Error('target, precondition, and expected selectors must be valid before dispatch');
      for (const assertion of [args.precondition, args.expected]) {
        if (assertion.valueContains !== undefined && (typeof assertion.valueContains !== 'string' || assertion.valueContains.length > 200)) throw new Error('invalid accessible value condition');
        if (assertion.exists !== undefined && typeof assertion.exists !== 'boolean') throw new Error('assertion.exists must be boolean');
      }
      if (args.action === 'type_text' && (typeof args.text !== 'string' || !args.text.length || args.text.length > 1000 || /password|passcode|one[- ]time|\bOTP\b|api[_ -]?key|upi|payment/i.test(args.context ?? ''))) throw new Error('text is empty, too long, or marked as credential/payment data');
      if (args.action === 'press_key' && !['Return', 'Tab', 'Escape', 'Space', 'Delete', 'Up', 'Down', 'Left', 'Right'].includes(args.key)) throw new Error('key is outside the bounded key set');
      let foregroundActivation = null;
      const activationEvidence = [];
      if (args.interactionMode === 'foreground') {
        if (args.action === 'click') {
          const running = (await computer.request('apps')).apps?.some(item => item.bundleId === app && item.allowed === true) === true;
          foregroundActivation = running
            ? await computer.request('open', {app, activateOnly: true, foregroundAuthorized: true})
            : await computer.request('open', {app, foregroundAuthorized: true});
        } else {
          foregroundActivation = await computer.request('open', {app, activateOnly: true, foregroundAuthorized: true});
        }
        if (foregroundActivation.opened !== true || foregroundActivation.userInterrupted === true) throw new Error('foreground activation was interrupted; no desktop action was dispatched');
        activationEvidence.push(foregroundActivation);
      }
      const observeArgs = {app, ...(args.pid ? {pid: args.pid} : {}), ...(args.windowTitle ? {windowTitle: args.windowTitle} : {}), budgetMs: 5000, limit: 1500};
      const observeTarget = async () => requireWindowScope(await computer.request('observe', observeArgs));
      let before;
      let foregroundReopened = false;
      try {
        before = await observeTarget();
      } catch (error) {
        if (args.interactionMode !== 'foreground' || args.action !== 'click' || !['NO_WINDOW', 'INVALID_WINDOW'].includes(error?.code)) throw error;
        foregroundActivation = await computer.request('open', {app, reopenExisting: true, foregroundAuthorized: true});
        if (foregroundActivation.opened !== true || foregroundActivation.reopened !== true || foregroundActivation.userInterrupted === true) throw new Error('the allowlisted app window could not be safely reopened; no desktop action was dispatched');
        activationEvidence.push(foregroundActivation);
        foregroundReopened = true;
        before = await observeTarget();
      }
      const target = selectUnique(before.nodes ?? [], args.selector);
      if (args.action === 'click' && target.role !== 'AXButton') throw new Error('computer-use click requires a uniquely identified accessible button');
      const precondition = assertionMatches(before.nodes, args.precondition);
      if (!precondition.matched) throw new Error('precondition did not match the observed UI; nothing was dispatched');
      const beforeExpectedMatches = (before.nodes ?? []).filter(node => matchesSelector(node, args.expected.selector)).length;
      if (args.action === 'click') {
        var actionResult;
        if (args.interactionMode === 'non_interrupting') {
          if (target.role !== 'AXButton' || !process.env.OPENCOMPUTER_BACKGROUND_APPS?.split(',').includes(app)) throw new Error('background mode only allows an administrator-approved AXButton');
          actionResult = await computer.request('click', {app, snapshot: before.snapshot, element: target.id, waitMs: 2000, changes: false, nonInterrupting: true, accessibilityOnly: true});
        } else {
          actionResult = await computer.request('click', {app, snapshot: before.snapshot, element: target.id, waitMs: 2000, changes: false, ...(args.interactionMode === 'foreground' ? {foregroundAuthorized: true, accessibilityOnly: true} : {})});
        }
      } else if (args.action === 'type_text') {
        actionResult = await computer.request('typeText', {app, snapshot: before.snapshot, element: target.id, text: args.text, waitMs: 2000, changes: false, ...(args.interactionMode === 'foreground' ? {foregroundAuthorized: true} : {})});
      } else {
        actionResult = await computer.request('pressKey', {app, snapshot: before.snapshot, element: target.id, key: args.key, waitMs: 2000, changes: false, ...(args.interactionMode === 'foreground' ? {foregroundAuthorized: true} : {})});
      }
      const after = requireWindowScope(await computer.request('observe', {app, ...(args.pid ? {pid: args.pid} : {}), ...(args.windowTitle ? {windowTitle: args.windowTitle} : {}), budgetMs: 5000, limit: 1500}));
      let verified = false;
      let evidence = 'no postcondition supplied';
      let valueMatched;
      if (args.expected) {
        const found = (after.nodes ?? []).filter(node => matchesSelector(node, args.expected.selector));
        if (args.expected.exists === false) {
          verified = found.length === 0;
          evidence = verified ? 'expected control absent after action' : 'expected control still present';
        } else if (found.length !== 1) {
          evidence = found.length ? 'postcondition selector is ambiguous' : 'postcondition control was not found';
        } else if (args.expected.valueContains !== undefined) {
          const expected = found[0];
          verified = String(expected.value ?? '').toLocaleLowerCase().includes(String(args.expected.valueContains).toLocaleLowerCase());
          valueMatched = verified;
          evidence = verified ? 'expected accessible value observed' : 'expected accessible value not observed';
        } else {
          verified = found.length === 1;
          evidence = `accessible ${args.expected.selector.field} observed after action`;
        }
      }
      const postcondition = assertionMatches(after.nodes, args.expected);
      verified = postcondition.matched;
      const interactionMode = args.interactionMode ?? 'foreground';
      const actionFrontmostUnchanged = actionResult?.frontmostUnchanged ?? null;
      const actionKeyboardFocusUnchanged = actionResult?.keyboardFocusUnchanged ?? null;
      const foregroundChanged = activationEvidence.some(item => item.foregroundChanged === true);
      const frontmostUnchanged = foregroundChanged ? false : actionFrontmostUnchanged;
      const activationFocusVerified = activationEvidence.length > 0 && activationEvidence.every(item => item.keyboardFocusVerified === true);
      const actionFocusVerified = actionResult?.keyboardFocusVerified === true;
      const keyboardFocusVerified = activationEvidence.length ? activationFocusVerified && actionFocusVerified : actionFocusVerified;
      const keyboardFocusUnchanged = keyboardFocusVerified
        ? (activationEvidence.length ? activationEvidence.every(item => item.keyboardFocusUnchanged === true) && actionKeyboardFocusUnchanged === true : actionKeyboardFocusUnchanged)
        : null;
      const nonInterruptingVerified = interactionMode !== 'non_interrupting' || (
        actionResult?.inputChannel === 'accessibility_action' &&
        actionResult?.focusChanged !== true && actionResult?.focusRestored !== true &&
        frontmostUnchanged === true
      );
      verified = verified && nonInterruptingVerified;
      result = {dispatched: true, app, action: args.action, control: {role: target.role, label: target.label, identifier: target.identifier}, beforeSnapshot: before.snapshot, afterSnapshot: after.snapshot, preconditionEvidence: precondition.evidence, verificationEvidence: {...postcondition.evidence, matchesBefore: beforeExpectedMatches}, verified, verification: evidence, interactionMode, inputChannel: actionResult?.inputChannel, frontmostUnchanged, keyboardFocusUnchanged, keyboardFocusVerified, foregroundChanged, foregroundReopened, foregroundActiveAfter: actionResult?.targetForegroundAfter === true, foregroundUserInterrupted: activationEvidence.some(item => item.userInterrupted === true) || actionResult?.userInterrupted === true, spaceStateVerified: false, nonInterruptingVerified, elapsedMs: Date.now() - startedAt};
      if (foregroundActivation) {
        result.spaceStateVerified = false;
      }
      if (args.action === 'type_text') result.textLength = args.text.length;
    }
  } else {
    throw new Error('unsupported operation');
  }
  process.stdout.write(JSON.stringify({ok: true, result}) + '\n');
} catch (error) {
  process.stdout.write(JSON.stringify({ok: false, error: {code: error.code ?? 'NATIVE_CONTROL_FAILED', message: String(error.message ?? error).slice(0, 500)}}) + '\n');
} finally {
  computer.close();
}
