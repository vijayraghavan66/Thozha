export type TaskFilter =
  | 'all'
  | 'active'
  | 'waiting-approval'
  | 'failed'
  | 'rejected'
  | 'completed';

export function taskListState(filter: TaskFilter): 'active' | 'completed' | 'all' {
  switch (filter) {
    case 'all':
      return 'all';
    case 'completed':
    case 'failed':
    case 'rejected':
      return 'completed';
    case 'active':
    case 'waiting-approval':
      return 'active';
  }
}
