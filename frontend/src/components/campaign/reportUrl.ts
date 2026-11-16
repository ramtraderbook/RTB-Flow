/** Stable evaluation identity; request links never confer approval. */
export const reportUrl = (campaignId: string, candidateId: string) =>
  `/campaigns/${encodeURIComponent(campaignId)}/candidates/${encodeURIComponent(candidateId)}/report`
