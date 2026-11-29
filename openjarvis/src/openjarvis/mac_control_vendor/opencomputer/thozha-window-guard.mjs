export function requireWindowScope(state) {
  if (!Array.isArray(state?.windows) || state.windows.length === 0) {
    const error = new Error('The allowlisted app has no accessible window; app-level menus and other root controls are not exposed.');
    error.code = 'NO_WINDOW';
    throw error;
  }
  return state;
}
