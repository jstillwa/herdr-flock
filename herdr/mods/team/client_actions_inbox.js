// Inbox-focused TeamClient mutation helpers attached to TeamClient.prototype.

export const teamClientInboxActions = {
  async answerQuestion(qid, payload = {}, opts = {}) {
    return this.hubRequest("POST", `/questions/${encodeURIComponent(qid)}/answer`, {
      body: payload || {},
      opts,
    });
  },
};
