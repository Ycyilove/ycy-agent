import { useReducer, useRef, useCallback, useEffect, useContext } from 'react';
import { AppContext } from './AppContext';
import { listAgentTasks, listFileLogs } from '../../services/api';

const EMPTY_WORKSPACE = { allowed: [], denied: [] };

const initialState = {
  sessions: {},
  tasks: {},
  activeSessionId: null,
  modelName: '',
  mode: 'agent',
  fileLog: [],
  trash: [],
  approvals: [],
  rightCollapsed: false,
  // 已被前端处理过的 approval id 集合。
  // 客户端权威，不会被后端 SSE 覆盖。
  resolvedApprovalIds: new Set(),
  sessionLatestTurn: {}, // ← 新增：key:sessionId, value:最新turn_id
};

function reducer(state, action) {
  switch (action.type) {
    case 'SET_MODE': {
      if (!['ask', 'agent'].includes(action.mode)) return state;
      return { ...state, mode: action.mode };
    }

    case 'SET_MODEL':
      return { ...state, modelName: action.modelName };

    case 'CREATE_SESSION': {
      const { id, name } = action;
      const existing = state.sessions[id];
      if (existing) {
        return {
          ...state,
          activeSessionId: state.activeSessionId ?? id,
        };
      }
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [id]: {
            id,
            name: name || '新会话',
            taskIds: [],
            activeTaskId: null,
            workspace: { ...EMPTY_WORKSPACE },   // ← 会话级工作区，默认空
          },
        },
        activeSessionId: state.activeSessionId ?? id,
      };
    }

    case 'DELETE_SESSION': {
      const session = state.sessions[action.id];
      if (!session) return state;
      const tasks = { ...state.tasks };
      for (const taskId of session.taskIds) delete tasks[taskId];
      const sessions = { ...state.sessions };
      delete sessions[action.id];
      const remainingIds = Object.keys(sessions);
      return {
        ...state,
        sessions,
        tasks,
        activeSessionId:
          state.activeSessionId === action.id
            ? remainingIds[0] || null
            : state.activeSessionId,
      };
    }

    case 'SET_ACTIVE_SESSION':
      return { ...state, activeSessionId: action.id };

    case 'SET_SESSION_NAME': {
      const session = state.sessions[action.id];
      if (!session) return state;
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.id]: { ...session, name: action.name },
        },
      };
    }

    case 'ADD_TASK': {
      const { task } = action;
      const session = state.sessions[task.sessionId];
      if (!session) return state;
      return {
        ...state,
        tasks: { ...state.tasks, [task.id]: task },
        sessions: {
          ...state.sessions,
          [task.sessionId]: {
            ...session,
            taskIds: session.taskIds.includes(task.id)
              ? session.taskIds
              : [...session.taskIds, task.id],
            activeTaskId: task.id,
          },
        },
      };
    }

    case 'UPDATE_TASK': {
      const task = state.tasks[action.id];
      if (!task) return state;
      return {
        ...state,
        tasks: { ...state.tasks, [action.id]: { ...task, ...action.patch } },
      };
    }

    // ✅ 新增：专门用于更新最终回复的 Action
    case 'SET_LAST_ANSWER': {
      const task = state.tasks[action.id];
      if (!task) return state;
      return {
        ...state,
        tasks: {
          ...state.tasks,
          [action.id]: { ...task, lastAnswer: action.text },
        },
      };
    }

    case 'DELETE_TASK': {
      const task = state.tasks[action.id];
      if (!task) return state;

      const tasks = { ...state.tasks };
      delete tasks[action.id];

      const session = state.sessions[task.sessionId];
      if (!session) {
        return { ...state, tasks };
      }

      const remainingTaskIds = session.taskIds.filter(
        (id) => id !== action.id
      );
      return {
        ...state,
        tasks,
        sessions: {
          ...state.sessions,
          [task.sessionId]: {
            ...session,
            taskIds: remainingTaskIds,
            // 删的是当前激活任务 → 回退到最后一个剩余任务
            activeTaskId:
              session.activeTaskId === action.id
                ? remainingTaskIds[remainingTaskIds.length - 1] || null
                : session.activeTaskId,
          },
        },
      };
    }

    case 'SET_ACTIVE_TASK': {
      const session = state.sessions[action.sessionId];
      if (!session) return state;
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [action.sessionId]: { ...session, activeTaskId: action.taskId },
        },
      };
    }

    case 'APPEND_STEP': {
      const { taskId, step } = action;
      const task = state.tasks[taskId];
      if (!task) return state;
      return {
        ...state,
        tasks: {
          ...state.tasks,
          [taskId]: { ...task, steps: [...(task.steps || []), step] },
        },
      };
    }

    case 'UPSERT_STEP': {
      const { taskId, step } = action;
      const task = state.tasks[taskId];
      if (!task) return state;
      const steps = task.steps || [];
      const exists = steps.some((item) => item.id === step.id);
      return {
        ...state,
        tasks: {
          ...state.tasks,
          [taskId]: {
            ...task,
            steps: exists
              ? steps.map((item) =>
                  item.id === step.id ? { ...item, ...step } : item
                )
              : [...steps, step],
          },
        },
      };
    }

    case 'UPDATE_STEP': {
      const { taskId, stepId, patch } = action;
      const task = state.tasks[taskId];
      if (!task) return state;
      return {
        ...state,
        tasks: {
          ...state.tasks,
          [taskId]: {
            ...task,
            steps: (task.steps || []).map((step) =>
              step.id === stepId ? { ...step, ...patch } : step
            ),
          },
        },
      };
    }

    case 'HYDRATE_TASKS': {
      const { sessionId, tasks } = action;
      const session = state.sessions[sessionId];
      if (!session) return state;

      const newTasks = { ...state.tasks };
      const taskIds = [];
      
      // ✅ 关键修复：在 hydration 阶段，不要立即标记为 interrupted
      // 而是让后续的逻辑去判断是否有 pending approval
      for (const task of tasks) {
        newTasks[task.id] = task;
        taskIds.push(task.id);
      }

      return {
        ...state,
        tasks: newTasks,
        sessions: {
          ...state.sessions,
          [sessionId]: {
            ...session,
            taskIds,
            activeTaskId:
              session.activeTaskId ||
              taskIds[taskIds.length - 1] ||
              null,
          },
        },
      };
    }

    case 'HYDRATE_FILE_LOG': {
      // 合并策略：保留本地已有的，追加后端拉回的，按 time 去重倒序
      const incoming = action.logs || [];
      const existingIds = new Set(state.fileLog.map((e) => e.id));
      const merged = [
        ...state.fileLog,
        ...incoming.filter((e) => !existingIds.has(e.id)),
      ];
      merged.sort((a, b) => (b.time || 0) - (a.time || 0));
      return {
        ...state,
        fileLog: merged.slice(0, 200),
      };
    }

    case 'ADD_TASK_RESOURCE': {
      const { taskId, resource } = action;
      const task = state.tasks[taskId];
      if (!task) return state;
      const existing = task.resources || [];
      // 按 id 去重
      if (existing.some((r) => r.id === resource.id)) return state;
      return {
        ...state,
        tasks: {
          ...state.tasks,
          [taskId]: {
            ...task,
            resources: [...existing, resource],
          },
        },
      };
    }

    case 'ADD_FILE_LOG':
      return {
        ...state,
        fileLog: [action.entry, ...state.fileLog].slice(0, 200),
      };

    case 'ADD_TRASH':
      return { ...state, trash: [...state.trash, action.item] };

    case 'RESTORE_TRASH': {
      const item = state.trash.find((t) => t.id === action.id);
      if (!item) return state;
      return {
        ...state,
        trash: state.trash.filter((t) => t.id !== action.id),
        fileLog: [
          {
            id: `log-${Date.now()}`,
            action: 'restore',
            path: item.path,
            time: Date.now(),
            status: 'success',
          },
          ...state.fileLog,
        ],
      };
    }

    case 'PURGE_TRASH':
      return {
        ...state,
        trash: state.trash.filter((item) => item.id !== action.id),
      };

    case 'ADD_APPROVAL':
      return {
        ...state,
        approvals: [
          ...state.approvals.filter((item) => item.id !== action.item.id),
          action.item,
        ],
      };

    case 'RESOLVE_APPROVAL': {
      const nextResolved = new Set(state.resolvedApprovalIds);
      nextResolved.add(action.id);
      return {
        ...state,
        approvals: state.approvals.filter((item) => item.id !== action.id),
        resolvedApprovalIds: nextResolved,
      };
    }

    // ── 工作区：作用在会话上 ──
    case 'ADD_WORKSPACE_DIR': {
      const sessionId = action.sessionId ?? state.activeSessionId;
      const session = state.sessions[sessionId];
      if (!session) return state;
      const workspace = session.workspace || EMPTY_WORKSPACE;
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [sessionId]: {
            ...session,
            workspace: {
              ...workspace,
              allowed: [...workspace.allowed, action.dir],
            },
          },
        },
      };
    }

    case 'REMOVE_WORKSPACE_DIR': {
      const sessionId = action.sessionId ?? state.activeSessionId;
      const session = state.sessions[sessionId];
      if (!session) return state;
      const workspace = session.workspace || EMPTY_WORKSPACE;
      return {
        ...state,
        sessions: {
          ...state.sessions,
          [sessionId]: {
            ...session,
            workspace: {
              ...workspace,
              allowed: workspace.allowed.filter(
                (dir) => dir.path !== action.path
              ),
            },
          },
        },
      };
    }

    case 'TOGGLE_RIGHT':
      return { ...state, rightCollapsed: !state.rightCollapsed };

          case 'TASK_STARTED': {
      const { sessionId, turnId } = action;
      return {
        ...state,
        sessionLatestTurn: {
          ...state.sessionLatestTurn,
          [sessionId]: turnId,
        },
      };
    }

    case 'APPROVAL_REQUIRED': {
      const { taskId, stepId, approval } = action.payload;
      return {
        ...state,
        tasks: state.tasks.map(task => {
          if (task.id !== taskId) return task;
          return {
            ...task,
            steps: task.steps.map(step => {
              if (step.id !== stepId) return step;
              // 将审批信息挂载到 step 上，触发 ApprovalCard 渲染
              return { ...step, status: 'waiting_approval', approval };
            }),
          };
        }),
      };
    }
    
    default:
      return state;
  }
}

export function AppProvider({ children }) {
  const [state, dispatch] = useReducer(reducer, initialState);
  const streamsRef = useRef(new Map());
  const hydratedSessionsRef = useRef(new Set());

  const registerStream = useCallback((taskId, controller) => {
    const existing = streamsRef.current.get(taskId);
    if (existing) existing.abort();
    streamsRef.current.set(taskId, controller);
  }, []);

  const clearStream = useCallback((taskId) => {
    streamsRef.current.delete(taskId);
  }, []);

  const abortStream = useCallback((taskId) => {
    const controller = streamsRef.current.get(taskId);
    if (controller) {
      controller.abort();
      streamsRef.current.delete(taskId);
    }
  }, []);

  // ✅ 关键修复：智能标记中断任务
  // 只有当任务处于 running/waiting 状态，且**没有**待处理的审批时，才标记为 interrupted。
  // 如果有待处理审批，保持 waiting 状态，让 UI 渲染审批框。
  const markInterruptedTasks = useCallback((tasks) => {
    for (const task of tasks) {
      if (task.status === 'running' || task.status === 'waiting') {
        // 检查是否有未解决的审批
        const hasPendingApproval = task.steps?.some(
          step => step.status === 'waiting' && step.approval && !state.resolvedApprovalIds.has(step.approval.id)
        );

        if (!hasPendingApproval) {
          dispatch({
            type: 'UPDATE_TASK',
            id: task.id,
            patch: {
              status: 'interrupted',
              interruptedAt: Date.now(),
            },
          });
        } else {
          console.log(`[dsh][hydrate] Task ${task.id} has pending approval, keeping status as ${task.status}`);
        }
      }
    }
  }, [state.resolvedApprovalIds]);

  // activeSessionId 变化时拉取该会话的任务
  useEffect(() => {
    const sessionId = state.activeSessionId;
    if (!sessionId) return;
    if (hydratedSessionsRef.current.has(sessionId)) return;
    if (!state.sessions[sessionId]) return;

    hydratedSessionsRef.current.add(sessionId);

    listAgentTasks(sessionId)
      .then((data) => {
        const tasks = (data.tasks || []).map((task) => ({
          ...task,
          id: task.id || task.task_id,
          sessionId: task.sessionId || task.session_id,
          steps: task.steps || [],
          createdAt: task.createdAt || task.created_at,
        }));
        console.log('[dsh][hydrate] 恢复任务', {
          sessionId,
          taskCount: tasks.length,
        });
        dispatch({ type: 'HYDRATE_TASKS', sessionId, tasks });
        
        // 延迟一点执行标记，确保 state 已更新
        setTimeout(() => {
            markInterruptedTasks(tasks);
        }, 100);
      })
      .catch((error) => {
        console.warn('[dsh][hydrate] 拉取任务失败', { sessionId, error });
        hydratedSessionsRef.current.delete(sessionId);
      });
  }, [state.activeSessionId, state.sessions, markInterruptedTasks]);

  return (
    <AppContext.Provider
      value={{ state, dispatch, registerStream, clearStream, abortStream }}
    >
      {children}
    </AppContext.Provider>
  );
}

// ── 会话级工作区读取 hook ──
export function useActiveWorkspace() {
  const ctx = useContext(AppContext);
  if (!ctx) {
    throw new Error('useActiveWorkspace must be used within AppProvider');
  }
  const session = ctx.state.activeSessionId
    ? ctx.state.sessions[ctx.state.activeSessionId]
    : null;
  return session?.workspace || EMPTY_WORKSPACE;
}