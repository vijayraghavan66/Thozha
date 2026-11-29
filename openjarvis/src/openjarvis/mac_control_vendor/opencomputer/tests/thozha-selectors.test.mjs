import test from 'node:test';
import assert from 'node:assert/strict';
import {matchesSelector, selectUnique, validSelector} from '../thozha-selectors.mjs';
import {requireWindowScope} from '../thozha-window-guard.mjs';

const nodes = [
  {id: 1, role: 'AXButton', label: 'Increment counter', identifier: 'increment'},
  {id: 2, role: 'AXStaticText', label: 'Counter: 0', identifier: 'counter-value'},
];

test('selectors find exact accessible role, label, and identifier values', () => {
  assert.equal(selectUnique(nodes, {field: 'identifier', value: 'increment'}).id, 1);
  assert.equal(selectUnique(nodes, {field: 'label', value: 'Counter: 0'}).id, 2);
  assert.equal(selectUnique(nodes, {field: 'role', value: 'AXButton'}).id, 1);
});

test('selector comparison is case insensitive but does not use substring matches', () => {
  assert.equal(matchesSelector(nodes[0], {field: 'label', value: 'increment'}), false);
  assert.equal(selectUnique(nodes, {field: 'label', value: 'INCREMENT COUNTER'}).id, 1);
});

test('ambiguous accessible labels are refused', () => {
  assert.throws(
    () => selectUnique([...nodes, {...nodes[0], id: 3}], {field: 'label', value: 'Increment counter'}),
    /matched multiple controls/,
  );
});

test('missing and malformed selectors are refused without selecting a different control', () => {
  assert.throws(() => selectUnique(nodes, {field: 'label', value: 'Submit'}), /no accessible control/);
  assert.equal(validSelector({field: 'path', value: '/tmp'}), false);
  assert.equal(validSelector({field: 'identifier', value: 'x'.repeat(201)}), false);
});

test('windowless app roots are refused so system menu items cannot be exposed or acted on', () => {
  assert.throws(() => requireWindowScope({windows: [], nodes: [{label: 'Restart…'}]}), {code: 'NO_WINDOW'});
  const scoped = {windows: [{title: 'Fixture'}], nodes: [{label: 'Increment'}]};
  assert.equal(requireWindowScope(scoped), scoped);
});
