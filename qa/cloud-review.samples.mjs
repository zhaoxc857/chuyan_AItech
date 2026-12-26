// Minimal synthetic exports used only by the browser and unit tests.
import { randomUUID } from 'node:crypto';
import q from './cloud-review.js';

export function sample(slot, service='deepseek', task='c03') {
  const ds = service==='deepseek';
  const g = {
    ...(ds ? {actorService:"deepseek"} : {}),
    actorProvider:ds?'openai-compatible':'chatgpt-plan', judgeProvider:ds?'openai-compatible':'chatgpt-plan',
    actorModelId:ds?'deepseek-flash':'gpt-5.4', judgeModelId:ds?'deepseek-v4-pro':'gpt-5.4',
    providerProfileId:ds?'byok-deepseek-json-v1-claims-v1':'chatgpt-plan-claims-v1',
    scorerPolicyVersion:'1.0.0',promptVersion:'1.0.0',pipeline:'actor_judge_separated',samples:2,
  };
  const {group,codes,variants}=q.tasks[task];
  const quote=variants[slot][1];
  return {
    schemaVersion:'1.0.0',scenarioStableKey:task,reportId:randomUUID(),sessionId:randomUUID(),
    state:'REPORT_READY',quality:'complete',overallScore:75,generatedAt:'2026-01-01T12:01:07Z',
    export:{deidentified:true,exportedAt:'2026-01-01T13:01:07Z',notice:'本导出为个人脱敏副本，仅用于培训用途自查。',
      excludes:['internal_job_ids','provider_raw_outputs','assessment_samples','other_party_authorized_data']},
    generatedBy:g,comparisonKey:{
      comparisonGroup:group,equivalenceCalibrationVersion:'0.1.0',language:'zh-CN',inputContract:'text_only',
      modality:'text',rubricVersion:1,scriptFallbackUsed:false,comparable:true,
      providerProfileId:g.providerProfileId,judgeModelId:g.judgeModelId,promptVersion:g.promptVersion,scorerPolicyVersion:g.scorerPolicyVersion,
    },
    coverage:{completedTurns:2,maxCompletedTurns:8,boundCriteria:codes.length,observedCriteria:codes.length,notObservedCriteria:0},
    criteria:codes.map(code=>({code,status:'observed',level:4,finding:'私有评语，禁止外传',action:'私有建议',
      evidence:[{utteranceId:'answer-01',segmentId:'s2',quote,startCp:0,endCp:Array.from(quote).length}]}))
  };
}
