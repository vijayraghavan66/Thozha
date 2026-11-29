export function validSelector(selector) {
  return Boolean(
    selector &&
    ['role', 'label', 'identifier'].includes(selector.field) &&
    typeof selector.value === 'string' &&
    selector.value.trim().length > 0 &&
    selector.value.length <= 200,
  );
}

export function matchesSelector(node, selector) {
  const value = node?.[selector.field];
  return typeof value === 'string' && value.toLocaleLowerCase() === selector.value.toLocaleLowerCase();
}

export function selectUnique(nodes, selector) {
  if (!validSelector(selector)) throw new Error('selector must name an exact accessibility role, label, or identifier');
  const found = nodes.filter(node => matchesSelector(node, selector));
  if (found.length !== 1) {
    throw new Error(found.length ? 'selector matched multiple controls; use a unique accessibility identifier' : 'no accessible control matched the exact selector');
  }
  return found[0];
}
