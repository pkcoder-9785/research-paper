// Google Apps Script: roz subah 9 baje ke aas-paas GitHub par "Paper alerts" chalata hai,
// kyunki GitHub ka apna schedule bharosemand nahi hai.
//
// Setup: Project Settings > Script Properties mein GITHUB_TOKEN daaliye,
// phir upar function "setup" chunkar Run dabaiye. Token is code mein mat likhiye.

const WORKFLOW = 'https://api.github.com/repos/pkcoder-9785/research-paper/actions/workflows/paper-alerts.yml/dispatches';

function setup() {
  startPaperAlerts(); // galat token yahin pakda jayega
  ScriptApp.getProjectTriggers()
    .filter(t => t.getHandlerFunction() === 'startPaperAlerts')
    .forEach(t => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('startPaperAlerts')
    .timeBased().everyDays(1).atHour(9).nearMinute(7).inTimezone('Asia/Kolkata').create();
  console.log('Ho gaya. Ab roz subah 9 baje ke aas-paas chalega.');
}

function startPaperAlerts() {
  const token = PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN');
  if (!token) throw new Error('Script Properties mein GITHUB_TOKEN nahi mila.');
  const response = UrlFetchApp.fetch(WORKFLOW, {
    method: 'post',
    contentType: 'application/json',
    headers: { Authorization: 'Bearer ' + token.trim(), Accept: 'application/vnd.github+json' },
    payload: JSON.stringify({ ref: 'main', inputs: { only_if_due: 'true' } }),
    muteHttpExceptions: true,
  });
  // Error aane par Google khud email karta hai.
  if (response.getResponseCode() >= 300) {
    throw new Error('GitHub ne mana kiya (' + response.getResponseCode() + '): ' + response.getContentText());
  }
}
