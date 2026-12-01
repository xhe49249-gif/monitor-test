// Based on the Pydantic model in the backend

export interface Task {
  id: number;
  task_name: string;
  enabled: boolean;
  keyword: string;
  description: string | null;
  max_pages: number;
  personal_only: boolean;
  min_price: string | null;
  max_price: string | null;
  cron: string | null;
  next_run_at?: string | null;
  account_state_file?: string | null;
  account_strategy: 'auto' | 'fixed' | 'rotate';
  free_shipping?: boolean;
  new_publish_option?: string | null;
  region?: string | null;
  keyword_rules: string[];
  is_running: boolean;
}

export interface TaskCreateResponse {
  message: string;
  task: Task;
}

export type TaskUpdate = Partial<Omit<Task, 'id' | 'next_run_at' | 'is_running'>>;

export interface TaskCreate extends TaskUpdate {
  task_name: string;
  keyword: string;
  keyword_rules: string[];
}
