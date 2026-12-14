import { useState, useRef } from 'react';
import { approveAgentTask } from '../../services/api';
import { useApp } from '../../app/state/AppContext';

export default function ApprovalCard({ approval, taskId, stepId }) {
  const { dispatch, state } = useApp();
  const [busy, setBusy] = useState(false);
  const resolvedRef = useRef(false);

  const sessionId = approval.sessionId || approval.session_id;
  // 当前会话最新轮次
  const latestTurn = state.sessionLatestTurn?.[sessionId];
  // 当前这条审批对应的轮次
  const approvalTurn = approval.turn_id;
  // 判断是否过期：审批的turn < 当前会话最新turn → 说明用户已经发了新一轮提问，旧审批作废
  const isStale = approvalTurn != null && latestTurn != null && approvalTurn < latestTurn;

  const resolve = async (requestedAction) => {
    if (resolvedRef.current || busy || isStale) return;

    const resolvedAction = requestedAction === 'save-as' ? 'allow' : requestedAction;
    const currentTaskId = approval.taskId || taskId;
    const currentStepId = approval.stepId || stepId;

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
        undefined,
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

  const buttonDisabled = busy || resolvedRef.current || isStale;

  return (
    <div className={`rounded-md border border-[var(--warning)]/40 bg-[var(--warning)]/5 p-3 ${isStale ? 'opacity-60' : ''}`}>
      <div className="mb-2 flex items-start gap-2">
        <span className="mt-0.5 text-[var(--warning)]">⚠</span>
        <div className="min-w-0 flex-1">
          {isStale && (
            <div className="text-xs text-red-500 mb-1">该审批已过期（已有新一轮对话）</div>
          )}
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
          disabled={buttonDisabled}
          className="rounded-md bg-emerald-600 px-3 py-1 text-xs font-medium text-white transition-colors hover:bg-emerald-700 disabled:opacity-50"
        >
          允许
        </button>

        <button
          onClick={() => resolve('allow-session')}
          disabled={buttonDisabled}
          className="rounded-md bg-[var(--accent)] px-3 py-1 text-xs font-medium text-white transition-colors hover:bg-[var(--accent-hover)] disabled:opacity-50"
        >
          本次会话始终允许
        </button>

        <button
          onClick={() => resolve('deny')}
          disabled={buttonDisabled}
          className="rounded-md bg-red-600 px-3 py-1 text-xs font-medium text-white transition-colors hover:bg-red-700 disabled:opacity-50"
        >
          拒绝
        </button>

        {approval.canSaveAs && (
          <button
            onClick={() => resolve('save-as')}
            disabled={buttonDisabled}
            className="rounded-md border border-[var(--border)] px-3 py-1 text-xs text-[var(--muted)] transition-colors hover:border-[var(--border-hover)] hover:text-[var(--text)] disabled:opacity-50"
          >
            另存为…
          </button>
        )}
      </div>
    </div>
  );
}
