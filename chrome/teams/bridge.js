// Exactly one work tab drives one native process. Closing it drops every pending send.
let current = null;
function badge(label, color, title) {
  chrome.action.setBadgeText({text: label});
  chrome.action.setBadgeBackgroundColor({color});
  chrome.action.setTitle({title: 'Stella Teams · ' + title});
}
chrome.runtime.onConnect.addListener(tab => {
  if (tab.name !== 'stella' || tab.sender.frameId !== 0 || !tab.sender.tab ||
      tab.sender.origin !== 'https://teams.cloud.microsoft' || current) {
    tab.disconnect();
    return;
  }
  current = tab;
  const host = chrome.runtime.connectNative('ge.stella.teams');
  badge('…', '#6552b9', 'კავშირი');
  function close() {
    if (current !== tab) return;
    current = null;
    badge('OFF', '#9c3547', 'კავშირი შეწყდა');
    host.disconnect();
    tab.disconnect();
  }
  tab.onDisconnect.addListener(close);
  host.onDisconnect.addListener(close);
  host.onMessage.addListener(m => {
    if (current !== tab) return;
    if (m.kind === 'config') badge('…', '#6552b9', 'ჩატის შემოწმება');
    tab.postMessage(m);
  });
  tab.onMessage.addListener(m => {
    if (current !== tab) return;
    if (m.kind === 'state') {
      if (!m.ready) badge('!', '#9c3547', 'გახსენი სამუშაო Teams-ის ჩატები');
      else if (m.test) badge('TEST','#a25d09','ტესტი მხოლოდ საკუთარ ჩატში');
      else badge('ON','#197750','ჩართულია');
    }
    host.postMessage(m);
  });
});
