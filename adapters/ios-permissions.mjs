// WDA monitors alerts across native pages and WebViews. Only explicit permission actions
// belong here. Generic confirmation labels can also occur on business dialogs.
export const permissionLabels = [
  '无线局域网与蜂窝网络', '无线局域网与蜂窝数据', 'Wi-Fi & Cellular', 'Wi-Fi & Mobile Data',
  '使用App时允许', '使用 App 时允许', '使用应用时允许', '仅在使用App时允许', '使用App期间允许',
  'Allow While Using App', 'Allow While Using the App', 'While Using the App',
  '允许完全访问', '允许访问所有照片', '允许访问所有联系人', '完全访问', '全部允许', '允许全部',
  'Allow Full Access', 'Allow Access to All Photos', 'Allow Access to All Contacts',
  '允许', '允许粘贴', '允许跟踪', 'Allow', 'Allow Paste', 'Allow Tracking',
  '更改为始终允许', 'Change to Always Allow',
];
export const autoClickAlertSelector = '**/XCUIElementTypeButton[`label IN {' +
  permissionLabels.map(label => JSON.stringify(label)).join(', ') + '}`]';

export async function configurePermissions(session, request) {
  const endpoint = `/session/${session}/appium/settings`;
  await request('POST', endpoint, { settings: { autoClickAlertSelector } }, 8000);
  const settings = await request('GET', endpoint, null, 8000);
  return settings.autoClickAlertSelector === autoClickAlertSelector;
}
