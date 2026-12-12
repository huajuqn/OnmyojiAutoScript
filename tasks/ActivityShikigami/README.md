## 这里是约定哪些是需要更新的     ./script_test.py 是对应的测试

## 版本活动(牌中幻境)体力爬塔适配（本期）

进入路径：庭院右侧栏「版本活动」→ 活动主页「牌中幻境(探索)」→ 爬塔地图 →「探索 牌中幻境」条目 → 精英战斗准备界面(阵容界面)。
`page.py` 中 `page_va_hub` / `page_va_map` / `page_va_prep` 定义页面图；`run()` 只启用 `pass`，其余模式(ap/ap100/boss)跳过。

流程(`_run_pass`)：庭院进入一直到阵容界面，按配置只切换一次御魂(`switch_soul(I_VA_SHISHENLU, I_VA_FIRE_BUTTON)`) →
每轮检查门票数量(`O_REMAIN_PASS`，活动通用检测位置，准备界面右上角)、阵容锁定(`_lock_team_va`，未锁定自动锁定) →
点击挑战(`I_VA_FIRE_BUTTON`) → 通用战斗循环；直到 `general_climb.ap_limit` 次数达标或门票数为 0 退出。
本期只做 1 倍挑战，不操作五倍开关。

点击探索条目后只会是准备界面或弹窗二者之一(`wait_battle_or_next_layer` 识别
'battle'/'popup'/'baoxiang')；`handle_visible_popup()` 按可见弹窗类型分发处理：
「是否前往下一层?」弹窗点击确定(`I_NEXT_LAYER_COMFIRM`)后只会是下一层奖励弹窗
(`I_NEXT_LAYER_GET_REWARD`，`random_reward_click()` 随机周围点击关闭)或
「还有未领取宝箱」弹窗(`I_BAOXIANG_REWARD`)；宝箱弹窗(开局点击探索条目也可能
直接弹出)点击取消(`I_BAOXIANG_QUXIAO`)回到地图，`collect_map_baoxiang()` 全地图
识别宝箱(`I_TATAL_MAP_BAOXIANG`)逐个点击，「宝箱弹窗奖励」(`I_GET_BAOXIANG_TANGCHUANG`)
同样随机周围点击关闭，直到地图上没有宝箱再重新识别条目进入下一层；
弹窗处理失败或未关闭时放弃本轮点击。
每次战斗结束回到地图后也会先执行一次该全地图宝箱检测(`collect_map_baoxiang`)。
地图上的待拾取渡鸦道具(`I_TATAL_MAP_NIAO`, 和宝箱同层)由 `collect_map_niao()` 全地图识别
逐个点击: `find_map_niao()` 用鸟头/金眼/胸爪多边形掩码做 RGB 零均值归一化互相关
(阈值 0.85), 排除背景格子与翅膀扇动影响, 在弹窗暗化下也能命中; 点击后用领取奖励的
随机点击关闭奖励弹窗, 回到探索(地图)界面即结束本次拾取。点击探索条目弹出宝箱提示时,
取消后立即同时拾取宝箱和渡鸦; `enter_climb_prep_from_map` 有限重试, 不递归调用自身。

### 资源约定

- 新版本资源以 `va_*` 前缀命名(I_VA_* / O_VA_* / C_VA_*)，图片在 `as/`、`fire/` 目录。
- 只编辑 `as/image.json`、`as/click.json`、`fire/image.json`、`fire/ocr.json`，用
  `AssetsExtractor('tasks/ActivityShikigami').extract()` 生成 `assets.py`；
  `description` 字段即资源描述(生成时写入 assets.py 注释)，**不要手改 `assets.py`**。
- 截图必须为 1280×720 的模拟器实机画面；裁剪后用 `dev_tools/assets_test.py`
  (detect_image_detail / detect_ocr) 离线验证匹配与识别。

## 拾此一瞬活动适配

进入路径：庭院 → 拾此一瞬活动主页 → 磐长故地地图 → 已开放区域的挑战页。
`as/pages.json` 定义各层识别和入口，`page.py` 定义双向导航。

本期只适配 `pass`，默认运行顺序为 `pass`；已有配置中的 `ap`、`ap100`、`boss` 会跳过。
地图挑战无法切换门票种类，不操作旧的消耗模式切换按钮。

- 优先五倍且活动门票至少 5 张时点击困难，否则点击简单。困难免费五倍，
  不读取/消耗五倍券，也不点击五倍勾选框。每场返回后重新读取门票，少于 5 张立即改为简单。
- 简单/困难按钮同时显示，切换后连续两帧识别挑战消耗为 1/5 张才继续。
- `map_node.py` 提取黄色高亮菱形边框的颜色及 Canny 边缘特征，按多种边框大小
  比较四条斜边，结合高亮光带、下方暗色进度条排除建筑及技能光效。
  三条斜边足够确认，因此一条边或“战斗”文字被遮挡时仍可匹配。
  点击框中心，未进入挑战时尝试同一画面的其他候选。
- 找不到点位时左右上下平移，按有限路线覆盖地图，每次平移后重新提取特征。
  搜索最多 75 秒；搜索期间仅在确认的地图界面滑动，失败后明确报错。
  区域结束或节点刷新后返回地图重新搜索，不缓存旧点位坐标。
- 模式无法确认时不会点击挑战。挑战次数仍按实际战斗场数统计，五倍战斗算 1 场。

旧 `anniversary_timesx5` 字段保留兼容已保存的配置，本期 PASS 不受此开关影响。
资源变动应编辑 JSON 后使用 `AssetsExtractor('tasks/ActivityShikigami').extract()` 生成 `assets.py`。

离线回归：`toolkit/python.exe -m unittest dev_tools.test_activity_map_nodes -q`。



## 关于页面导航（`./as/page.json`文件）

#### 图片 `shi` 表示进入到活动的主页面，截图的时候往上截图一点，因为快结束的时候图片下方会显示还有多少小时结束

![image-20251220103009134](https://runhey-img-stg1.oss-cn-chengdu.aliyuncs.com/img3/202512201030265.png)

#### 图片`to_battle_main` 和 `to_battle_boss` 分别表示进入默认的挑战界面和boss挑战界面

![image-20251220103500219](https://runhey-img-stg1.oss-cn-chengdu.aliyuncs.com/img3/202512201035354.png)

#### 图片`check_battle_main` 表示到达了这个默认战斗界面       |  `battle_main_to_records`表示从这里进入式神录来切换御魂

#### 图片`check_battle_boss`  和 `battle_boss_to_records` 类似的

![image-20251220104003594](https://runhey-img-stg1.oss-cn-chengdu.aliyuncs.com/img3/202512201040758.png)

#### 可能需要更新的如 `back_green`、 `red_exit` 和 `skip_button`  这些表示退出的时候碰到的时候会出现的

#### OAS 内部有一个专门的类来存放通用的图片。  路径在`./tasks/GlobalGame/ui`  有需要直接使用

![image-20251220104718877](https://runhey-img-stg1.oss-cn-chengdu.aliyuncs.com/img3/202512201047907.png)

## 关于活动切换（`./as/image.json`文件）

#### 图片 `climb_mode_pass` 门票爬塔标志 | `climb_mode_ap` 体力爬塔标志 | `climb_mode_switch` 切换门票爬塔和体力爬塔按钮

![climb_mode_pass](https://raw.githubusercontent.com/AzurTian/ImgBed/master/blog/climb_mode_pass.png)

![climb_mode_ap](https://raw.githubusercontent.com/AzurTian/ImgBed/master/blog/1.png)

![climb_mode_switch](https://raw.githubusercontent.com/AzurTian/ImgBed/master/blog/2.png)


## 关于战斗更新 （`./fire/ocr.json`文件）

#### OCR `remain_ap`  表示体力模式下剩余多少次数  `fire` 表示点击挑战

![image-20251220111306772](https://runhey-img-stg1.oss-cn-chengdu.aliyuncs.com/img3/202512201113931.png)

活动币模式下 `remain_pass`  和 boss 模式下也是类似

![image-20251220111505769](https://runhey-img-stg1.oss-cn-chengdu.aliyuncs.com/img3/202512201115927.png)

