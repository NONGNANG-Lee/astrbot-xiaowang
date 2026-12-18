"""Offline theme, routing and pixel-alignment checks. Requires Playwright + Chromium.
Set WOW_PANEL_BROWSER to a local Chromium executable if needed.
"""
from pathlib import Path
import os, mimetypes, unittest
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright, expect
ROOT = next((Path(__file__).resolve().parents[1] / "pages").iterdir())
BRIDGE = """
let config = {dyn_comment_watch_hours:6, output_block_keywords:['无限']};
const fields=['live','end','guard','renew','dyn','comment'];
const flags=(...on)=>Object.fromEntries(fields.map(k=>[k,on.includes(k)]));
const room='bot:GroupMessage:123';
const gate={notify:true,notify_end:true,notify_dyn:true,notify_guard:true};
let data={
 labels:{live:'开播',end:'关播',guard:'上舰',renew:'续舰',dyn:'动态',comment:'置顶评论',
   dyn_video:'投稿视频',dyn_draw:'图文',dyn_article:'专栏',dyn_word:'纯文字',dyn_forward:'转发',
   dyn_live:'直播卡片',dyn_music:'音频',dyn_other:'其他动态'},
 disabled_dynamic:['dyn_live','dyn_other'],global:{enable_notifications:true,enable_guard_notifications:true,enable_end_notifications:true},
 groups:[{umo:room,label:'群A',guard:true,reachable:true,platform:'bot',gates:{...gate}},
         {umo:'bot:GroupMessage:456',label:'群B',guard:true,reachable:true,platform:'bot',gates:{...gate}},
         {umo:'bot2:GroupMessage:789',label:'群C',guard:false,reachable:true,platform:'bot2',gates:{...gate}}],
 creators:[{uid:'101',uname:'云朵',targets:[{umo:room,revision:'r1',receive:flags('live','end','guard','renew'),mention:flags('guard','renew')}]},
   {uid:'102',uname:'星河',targets:[{umo:room,revision:'r2',receive:flags('live','end','guard','renew'),mention:flags()}]},
   {uid:'103',uname:'练琴的小熊',targets:[{umo:room,revision:'r3',receive:flags('dyn'),mention:flags()}]},
   {uid:'104',uname:'水月和风',targets:[{umo:room,revision:'r4',receive:flags('live'),mention:flags()}]}]
};
window.AstrBotPluginPage = {
 ready: () => Promise.resolve(),
 apiGet: async path => ({status:'ok',data:path==='page/notify'?structuredClone(data):{
  ...config,session_ok:true,monitor_running:true,monitors:12,max_monitors:50,
  check_interval:60,dynamic_check_interval:180,groups:[
    {value:'bot:GroupMessage:123',label:'群A',official:true},
    {value:'other:GroupMessage:456',label:'群B',official:false}
  ],rows:[],records:[],shots:[],
  live:{rows:[]},dynamic:{rows:[]},config:{shot_enabled:true,shot_quality:85,shot_max_height:8000},
  match_types:[{value:'exact',label:'精确'}],formats:[{value:'text',label:'文本'}],
  rules:[],scopes:[{value:'global',label:'全局'}],stats:{total:12,enabled:10,hits:12345},enabled:true
 }}),
 apiPost: async (path,body) => {
  window.lastPost={path,body:structuredClone(body)};
  if(window.failSave) throw new Error('模拟保存失败');
  if(path==='page/notify/save' && body.uid){
    let creator = data.creators.find(c=>c.uid===body.uid);
    if(!creator){
      creator={uid:body.uid,uname:'',targets:[]};
      data.creators.push(creator);
    }
    let entry=creator.targets.find(t=>t.umo===body.umo);
    if(!entry){entry={umo:body.umo};creator.targets.push(entry);}
    Object.assign(entry,structuredClone(body),{revision:'updated'});
    return {status:'ok',data:structuredClone(data)};
  }
  if(path==='page/config/save') config={...config,...body};
  return {status:'ok',data:path==='page/config/save'?config:body};
 }
};
"""
class PanelLayoutTests(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  cls.pw=sync_playwright().start()
  cls.browser=cls.pw.chromium.launch(headless=True,**({'executable_path':os.environ['WOW_PANEL_BROWSER']} if os.environ.get('WOW_PANEL_BROWSER') else {}))
 @classmethod
 def tearDownClass(cls):
  cls.browser.close();cls.pw.stop()
 def setUp(self):
  self.context=self.browser.new_context(viewport={'width':1600,'height':1100})
  def serve(route):
   path=urlparse(route.request.url).path
   if path.endswith('bridge-sdk.js'):route.fulfill(body=BRIDGE,content_type='text/javascript; charset=utf-8');return
   file=ROOT/path.lstrip('/')
   if file.is_file() and file.parent==ROOT:route.fulfill(body=file.read_bytes(),content_type=(mimetypes.guess_type(file.name)[0] or 'text/plain')+'; charset=utf-8')
   else:route.fulfill(status=404)
  self.context.route('http://panel.test/**',serve)
  self.page=self.context.new_page();self.errors=[]
  self.page.on('pageerror',lambda e:self.errors.append(str(e)))
  self.page.goto('http://panel.test/index.html')
  expect(self.page.locator('.connection')).to_have_text('面板已连接')
 def tearDown(self):
  self.context.close();self.assertEqual(self.errors,[])
 def test_same_group_two_creators_and_draft_rollback(self):
  p=self.page
  p.get_by_role('button',name='UP 主提醒',exact=True).click()
  receive=lambda k:p.get_by_role('checkbox',name='接收 '+k,exact=True)
  ping=lambda k:p.get_by_role('switch',name='@全体成员 '+k,exact=True)
  expect(p.locator('.creator-title')).to_contain_text('云朵')
  expect(ping('上舰')).to_be_checked()
  p.get_by_role('button',name='只收动态',exact=True).click()
  expect(receive('动态')).to_be_checked()
  for k in ('开播','关播','上舰','续舰','置顶评论'):
   expect(receive(k)).not_to_be_checked()
   expect(ping(k)).to_be_disabled()
  ping('动态').click()
  p.locator('#creatorTarget').select_option('bot:GroupMessage:456')
  expect(p.locator('#creatorTarget')).to_have_value('bot:GroupMessage:123')
  p.evaluate('window.failSave=true')
  p.locator('#creatorSave').click()
  expect(p.locator('#toast')).to_contain_text('模拟保存失败')
  expect(ping('动态')).to_be_checked()
  expect(p.locator('#creatorSave')).to_be_enabled()
  p.evaluate('window.failSave=false')
  p.locator('#creatorSave').click()
  expect(p.locator('#creatorStatus')).to_have_text('当前设置已保存')
  a=p.evaluate('window.lastPost.body')
  self.assertEqual((a['uid'],a['umo'],a['revision']),('101','bot:GroupMessage:123','r1'))
  self.assertEqual([k for k,v in a['receive'].items() if v],['dyn'])
  p.locator('[data-uid="102"]').click()
  expect(ping('动态')).not_to_be_checked()
  p.get_by_role('button',name='只收开播',exact=True).click()
  expect(receive('关播')).not_to_be_checked()
  ping('开播').click()
  p.locator('#creatorSave').click()
  expect(p.locator('#creatorStatus')).to_have_text('当前设置已保存')
  b=p.evaluate('window.lastPost.body')
  self.assertEqual((b['uid'],b['umo'],b['revision']),('102',a['umo'],'r2'))
  self.assertEqual([k for k,v in b['receive'].items() if v],['live'])
  p.locator('[data-uid="101"]').click()
  expect(ping('动态')).to_be_checked()
  expect(ping('开播')).not_to_be_checked()
  expect(receive('开播')).not_to_be_checked()
 def test_dynamic_overrides_and_narrow_layout(self):
  p=self.page
  p.get_by_role('button',name='UP 主提醒',exact=True).click()
  p.locator('#creatorSearch').fill('103')
  expect(p.locator('.creator-pick')).to_have_count(1)
  p.locator('.creator-pick').click()
  p.locator('.rule-more summary').click()
  expect(p.get_by_role('switch')).to_have_count(14)
  ping=lambda k:p.get_by_role('switch',name='@全体成员 '+k,exact=True)
  receive=lambda k:p.get_by_role('checkbox',name='接收 '+k,exact=True)
  ping('动态').click()
  expect(ping('置顶评论')).not_to_be_checked()
  expect(ping('直播卡片')).to_be_checked()
  expect(ping('开播')).not_to_be_checked()
  ping('投稿视频').click()
  expect(ping('投稿视频')).not_to_be_checked()
  expect(ping('图文')).to_be_checked()
  receive('图文').click()
  expect(ping('图文')).to_be_disabled()
  expect(p.locator('.rule-more summary')).to_contain_text('2 项单独设置')
  p.get_by_role('button',name='@全体成员 投稿视频恢复跟随动态',exact=True).click()
  expect(ping('投稿视频')).to_be_checked()
  p.get_by_role('button',name='接收 图文恢复跟随动态',exact=True).click()
  expect(ping('图文')).to_be_enabled()
  expect(p.locator('.rule-more summary')).to_contain_text('全部跟随动态')
  for w in (390,320,768,1200):
   p.set_viewport_size({'width':w,'height':844})
   self.assertGreaterEqual(ping('开播').bounding_box()['width'],30)
   self.assertLessEqual(p.evaluate("document.documentElement.scrollWidth"),w)
   self.assertTrue(p.locator('.notify-wrap').evaluate("n=>n.scrollWidth<=n.clientWidth"))
  p.locator('#creatorRevert').click()
  expect(ping('动态')).not_to_be_checked()
 def test_add_creator_and_second_group(self):
  p=self.page
  p.get_by_role('button',name='UP 主提醒',exact=True).click()
  p.locator('#creatorAdd').click()
  p.locator('#modalInput').fill('123456')
  p.locator('#modalOk').click()
  p.locator('#creatorTarget').select_option('bot:GroupMessage:456')
  expect(p.locator('.rule-choice input:checked')).to_have_count(0)
  p.get_by_role('button',name='只收动态',exact=True).click()
  p.locator('#creatorSave').click()
  expect(p.locator('#creatorStatus')).to_have_text('当前设置已保存')
  self.assertEqual(p.evaluate('window.lastPost.body.uid'),'123456')
  p.locator('#creatorTarget').select_option('bot2:GroupMessage:789')
  expect(p.get_by_role('checkbox',name='接收 上舰',exact=True)).to_be_disabled()
  p.get_by_role('button',name='只收开播',exact=True).click()
  p.locator('#creatorSave').click()
  expect(p.locator('#creatorStatus')).to_have_text('当前设置已保存')
  p.locator('#creatorTarget').select_option('bot:GroupMessage:456')
  expect(p.get_by_role('checkbox',name='接收 动态',exact=True)).to_be_checked()
  expect(p.get_by_role('checkbox',name='接收 开播',exact=True)).not_to_be_checked()
 def test_subscription_picker_official_and_legacy(self):
  p=self.page
  p.get_by_role('button',name='批量订阅',exact=True).click()
  p.locator('#btnAddSub').click()
  p.locator('#subUid').fill('123')
  p.locator('[data-sub-pick="bot:GroupMessage:123"]').check()
  expect(p.locator('[data-sub-at="bot:GroupMessage:123"]')).to_have_count(0)
  p.locator('[data-sub-pick="other:GroupMessage:456"]').check()
  p.locator('[data-sub-at="other:GroupMessage:456"]').check()
  p.locator('#btnSubOk').click()
  p.locator('#btnSaveSubs').click()
  p.wait_for_function("window.lastPost && window.lastPost.path==='page/subscriptions/save'")
  targets=p.evaluate('window.lastPost.body.rows[0].targets')
  self.assertEqual({t['umo']:t['at_all'] for t in targets},
      {'bot:GroupMessage:123':False,'other:GroupMessage:456':True})
 def test_comment_watch_window_save(self):
  p=self.page
  p.get_by_role('button',name='批量订阅',exact=True).click()
  p.locator('#tabDynamic').click()
  expect(p.locator('#commentWatchHours')).to_have_value('6')
  p.locator('#commentWatchHours').fill('12')
  p.locator('#btnSaveCommentWatch').click()
  p.wait_for_function("window.lastPost && window.lastPost.path==='page/config/save'")
  self.assertEqual(p.evaluate('window.lastPost.body'),{'dyn_comment_watch_hours':12})
  expect(p.locator('#commentWatchHours')).to_be_enabled()
  p.evaluate('window.lastPost=null')
  p.locator('#commentWatchHours').fill('73')
  p.locator('#btnSaveCommentWatch').click()
  expect(p.locator('#toast')).to_contain_text('1–72')
  self.assertIsNone(p.evaluate('window.lastPost'))
  p.locator('#tabLive').click()
  expect(p.locator('#commentWatchSettings')).to_be_hidden()
 def test_output_block_keywords_visible_save_and_clear(self):
  p=self.page
  p.get_by_role('button',name='插件设置',exact=True).click()
  keywords=p.get_by_label('输出屏蔽关键词',exact=True)
  expect(keywords).to_be_visible();expect(keywords).to_have_value('无限')
  keywords.fill('无限\n 广告 \n无限\n\n')
  p.get_by_role('button',name='总览',exact=True).click()
  p.get_by_role('button',name='插件设置',exact=True).click()
  expect(keywords).to_have_value('无限\n 广告 \n无限\n\n')
  p.locator('#btnSaveOutputFilter').click()
  expect(p.locator('#outputFilterStatus')).to_contain_text('已保存')
  self.assertEqual(p.evaluate('window.lastPost'),{'path':'page/config/save','body':{'output_block_keywords':['无限','广告']}})
  p.locator('#btnReload').click()
  expect(keywords).to_have_value('无限\n广告')
  keywords.fill('');p.locator('#btnSaveOutputFilter').click()
  expect(p.locator('#outputFilterStatus')).to_contain_text('已保存')
  self.assertEqual(p.evaluate('window.lastPost.body.output_block_keywords'),[])
 def test_output_block_keywords_failed_save_preserves_draft(self):
  p=self.page
  p.get_by_role('button',name='插件设置',exact=True).click()
  keywords=p.get_by_label('输出屏蔽关键词',exact=True)
  keywords.fill('广告');p.evaluate('window.failSave=true')
  p.locator('#btnSaveOutputFilter').click()
  expect(p.locator('#toast')).to_contain_text('模拟保存失败')
  expect(keywords).to_have_value('广告')
  expect(p.locator('#btnSaveOutputFilter')).to_be_enabled()
 def test_brand_icon_without_external_asset_access(self):
  p=self.page
  self.context.route('**/logo.svg',lambda route:route.fulfill(status=403,body='asset token required'))
  p.reload()
  expect(p.locator('.connection')).to_have_text('面板已连接')
  icon=p.locator('.brand-symbol')
  expect(icon).to_be_visible()
  self.assertTrue(icon.evaluate("node => node.tagName.toLowerCase() === 'svg' ? node.querySelectorAll('path').length > 0 : node.complete && node.naturalWidth > 0"),'brand icon must render without a separate unauthenticated asset request')
 def test_theme_and_storage(self):
  p=self.page
  expect(p.locator('html')).to_have_attribute('data-theme','light')
  p.locator('#panelTheme').click()
  expect(p.locator('html')).to_have_attribute('data-theme','dark')
  p.reload();expect(p.locator('html')).to_have_attribute('data-theme','dark')
  p.evaluate("() => {Storage.prototype.setItem=()=>{throw Error('blocked')};}")
  p.locator('#panelTheme').click();expect(p.locator('html')).to_have_attribute('data-theme','light')
 def test_dialog_and_save_wire_contract(self):
  p=self.page
  if ROOT.name=='bililive-panel':
   p.get_by_role('button',name='批量订阅',exact=True).click();p.locator('#btnAddSub').click()
   expect(p.locator('#subMask')).to_be_visible()
   p.locator('#subCancel').click();expect(p.locator('#subMask')).to_be_hidden()
   p.locator('#btnSaveSubs').click()
   p.wait_for_function("window.lastPost && window.lastPost.path==='page/subscriptions/save'")
   self.assertEqual(p.evaluate('window.lastPost.body'),{'kind':'live','rows':[]})
  elif ROOT.name=='wuxianews-panel':
   p.locator('#btnPickGroup').click();expect(p.locator('#pickMask')).to_be_visible()
   p.locator('#pickClose').click();expect(p.locator('#pickMask')).to_be_hidden()
   p.locator('.nav-item').nth(3).click()
   p.locator('#cfgShotQuality').fill('80');p.locator('#btnSaveConfig').click()
   p.wait_for_function("window.lastPost && window.lastPost.path==='page/config/save'")
   self.assertEqual(p.evaluate('window.lastPost.body.shot_quality'),'80')
  else:
   p.locator('#btnNew').click();expect(p.locator('#editMask')).to_be_visible()
   p.locator('#fKeyword').fill('hello');p.locator('#fReply').fill('world')
   p.locator('#editSave').click();expect(p.locator('#editMask')).to_be_hidden()
   self.assertEqual(p.evaluate('window.lastPost.path'),'page/rules')
   self.assertEqual(p.evaluate('window.lastPost.body.keyword'),'hello')
   self.assertEqual(p.evaluate('window.lastPost.body.format'),'text')

 def test_routes_and_alignment(self):
  p=self.page
  for width in [1600,1440,768,390]:
   p.set_viewport_size({'width':width,'height':1100})
   for theme in ['light','dark']:
    if p.locator('html').get_attribute('data-theme')!=theme:p.locator('#panelTheme').click()
    for i in range(p.locator('.nav-item').count()):
     p.locator('.nav-item').nth(i).click()
     self.assertEqual(p.locator('.panel-view:visible').count(),1)
     self.assertTrue(p.evaluate('document.documentElement.scrollWidth <= innerWidth+1'),(width,theme,i))
     if os.environ.get('WOW_PANEL_SCREENSHOTS') and width in [1600,390]:
      out=Path(os.environ['WOW_PANEL_SCREENSHOTS']);out.mkdir(parents=True,exist_ok=True)
      p.screenshot(path=str(out/(ROOT.name+'-view'+str(i)+'-'+str(width)+'-'+theme+'.png')),full_page=True)

    p.locator('.nav-item').first.click()
    boxes=p.locator('.stat').evaluate_all("nodes=>nodes.map(n=>({top:n.getBoundingClientRect().top,label:n.querySelector('.l').getBoundingClientRect().top,value:n.querySelector('.n').getBoundingClientRect().top,before:getComputedStyle(n.querySelector('.l'),'::before').content}))")
    for a in boxes:
     self.assertEqual(a['before'],'none')
     for b in boxes:
      if abs(a['top']-b['top'])<1:
       self.assertAlmostEqual(a['label'],b['label'],delta=1)
       self.assertAlmostEqual(a['value'],b['value'],delta=1)
    if os.environ.get('WOW_PANEL_SCREENSHOTS') and width in [1600,390]:
     out=Path(os.environ['WOW_PANEL_SCREENSHOTS']);out.mkdir(parents=True,exist_ok=True)
     p.screenshot(path=str(out/(ROOT.name+'-'+str(width)+'-'+theme+'.png')),full_page=True)
if __name__=='__main__':unittest.main()
