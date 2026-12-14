import { useState, useRef } from 'react';
import { approveAgentTask } from '../../services/api';
import { useApp } from '../../app/state/AppContext';

export default function ApprovalCard({ approval, taskId, stepId }) {
  const { dispatch } = useApp();
  const [busy, setBusy] = useState(false);
  const resolvedRef = useRef(false);      // ← 用 ref，跨重渲染保持

  const resolve = async (requestedAction) => {
    if (resolvedRef.current || busy) return;

    const resolvedAction = requestedAction === 'save-as' ? 'allow' : requestedAction;
    const currentTaskId = approval.taskId || taskId;
    const currentStepId = approval.stepId || stepId;

    // session_id 后端必填，缺失就 422。先校验再置 resolved，
    // 避免缺字段时卡片被永久禁用。
    const sessionId = approval.sessionId || approval.session_id;
    if (!sessionId) {
      dispatch({
        type: 'UPDATE_STEP',
        taskId: currentTaskId,
        stepId: currentStepId,
        patch: {
          status: 'failed',
          label: '审批失败：缺少 sessionId（前端未收到 session 上下文）',
        },
      });
      dispatch({ type: 'UPDATE_TASK', id: currentTaskId, patch: { status: 'failed' } });
      return;
    }

    resolvedRef.current = true;
    setBusy(true);

    // 立刻把 step 状态改成 running，让父组件隐藏卡片
    if (currentStepId) {
      dispatch({
        type: 'UPDATE_STEP',
        taskId: currentTaskId,
        stepId: currentStepId,
        patch: { status: 'running' },
      });
    }
    dispatch({ type: 'RESOLVE_APPROVAL', id: approval.id });

    try {
      const stream = await approveAgentTask(
        currentTaskId,
        approval.id,
        resolvedAction,
        undefined,   // signal 占位
        sessionId,
      );
      for await (const event of stream.events()) {
        
        // ✅ 新增：处理最终回答事件
        if (event.type === 'answer') {
          dispatch({
            type: 'SET_LAST_ANSWER', // 确保你的 reducer 支持这个 action
            id: currentTaskId,
            text: event.text,
          });
          // 同时也 Upsert 一个 step，确保 TimelineStep 能渲染
          dispatch({
            type: 'UPSERT_STEP',
            taskId: currentTaskId,
            step: {
              id: `${currentTaskId}:approval-final-answer`,
              label: 'Agent 回复',
              status: 'done',
              kind: 'answer',
              log: event.text,
            },
          });
        }

        if (event.type === 'step' && event.step) {
          dispatch({ type: 'UPSERT_STEP', taskId: currentTaskId, step: event.step });
        } else if (event.type === 'file_log' && event.entry) {
          dispatch({ type: 'ADD_FILE_LOG', entry: event.entry });
        } else if (event.type === 'done') {
          dispatch({
            type: 'UPDATE_TASK',
            id: currentTaskId,
            patch: { status: event.task_status || 'done' },
          });
        } else if (event.type === 'error') {
          dispatch({
            type: 'UPDATE_STEP',
            taskId: currentTaskId,
            stepId: currentStepId,
            patch: { status: 'failed', label: event.message || '审批执行失败' },
          });
          dispatch({ type: 'UPDATE_TASK', id: currentTaskId, patch: { status: 'failed' } });
        }
      }
    } catch (error) {
      dispatch({
        type: 'UPDATE_STEP',
        taskId: currentTaskId,
        stepId: currentStepId,
        patch: { status: 'failed', label: error.message || '审批执行失败' },
      });
      dispatch({ type: 'UPDATE_TASK', id: currentTaskId, patch: { status: 'failed' } });
    } finally {
      setBusy(false);
    }
  };

  // 不再依赖 resolved state 隐藏卡片——父组件根据 step.status 处理

  return (
    <div className="rounded-md border border-[var(--warning)]/40 bg-[var(--warning)]/5 p-3">
      <div className="mb-2 flex items-start gap-2">
        <span className="mt-0.5 text-[var(--warning)]">⚠</span>
        <div className="min-w-0 flex-1">
          {approval.toolName && (
            <div className="text-[11px] text-[var(--muted)]">
              工具：<span className="font-mono">{approval.toolName}</span>
            </div>
          )}
          {approval.path && (
            <div className="mt-1 truncate font-mono text-[11px] text-[var(--muted)]" title={approval.path}>
              {approval.path}
            </div>
          )}
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <button
          onClick={() => resolve('allow')}
          disabled={busy || resolvedRef.current}
          className="rounded-md bg-[var(--warning)] px-3 py-1 text-xs font-medium text-[var(--bg)] transition-colors hover:bg-[var(--accent-hover)] disabled:opacity-50"
        >
          允许
        </button>
        <button
          onClick={() => resolve('deny')}
          disabled={busy || resolvedRef.current}
          className="rounded-md border border-[var(--border)] px-3 py-1 text-xs text-[var(--muted)] transition-colors hover:border-[var(--border-hover)] hover:text-[var(--text)] disabled:opacity-50"
        >
          拒绝
        </button>
        {approval.canSaveAs && (
          <button
            onClick={() => resolve('save-as')}
            disabled={busy || resolvedRef.current}
            className="rounded-md border border-[var(--border)] px-3 py-1 text-xs text-[var(--muted)] transition-colors hover:border-[var(--border-hover)] hover:text-[var(--text)] disabled:opacity-50"
          >
            另存为…
          </button>
        )}
        <button
          onClick={() => resolve('allow-session')}
          disabled={busy || resolvedRef.current}
          className="ml-auto text-[11px] text-[var(--dim)] transition-colors hover:text-[var(--muted)] disabled:opacity-50"
        >
          本次会话始终允许
        </button>
      </div>
    </div>
  );
}