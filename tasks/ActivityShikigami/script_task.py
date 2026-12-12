# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from enum import Enum, auto
from time import sleep
from datetime import datetime, timedelta
import cv2
import numpy as np
import random
from typing import Any
from cached_property import cached_property

from module.atom.image import RuleImage
from module.atom.click import RuleClick
from module.atom.ocr import RuleOcr
from module.base.protect import random_sleep
from module.base.timer import Timer
from module.exception import GameStuckError, TaskEnd
from module.logger import logger

from tasks.base_task import BaseTask
from tasks.Component.GeneralBattle.config_general_battle import GeneralBattleConfig
from tasks.ActivityShikigami.assets import ActivityShikigamiAssets
from tasks.ActivityShikigami.config import SwitchSoulConfig, GeneralBattleConfig, ActivityShikigami
from tasks.Component.BaseActivity.base_activity import BaseActivity
from tasks.Component.BaseActivity.config_activity import GeneralClimb
from tasks.Component.SwitchSoul.switch_soul import SwitchSoul
from tasks.GameUi.game_ui import GameUi
import tasks.Component.GeneralBattle.config_general_battle
import tasks.ActivityShikigami.page as game
from tasks.ActivityShikigami.map_node import BATTLE_NODE, SEARCH_ROUTE, find_battle_nodes


def _prepare_image_for_ocr(image: np.ndarray, asset: RuleOcr) -> np.ndarray:
    image_copy = image.copy()
    x, y, w, h = asset.roi
    roi_to_process = image_copy[y:y + h, x:x + w]
    if len(roi_to_process.shape) == 3:
        gray_image = cv2.cvtColor(roi_to_process, cv2.COLOR_BGR2GRAY)
    else:
        gray_image = roi_to_process
    # 自适应二值化
    _, binary_norm = cv2.threshold(gray_image, 127, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    _, binary_inv = cv2.threshold(gray_image, 127, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    if cv2.countNonZero(binary_norm) < cv2.countNonZero(binary_inv):
        binary_correct = binary_norm
    else:
        binary_correct = binary_inv
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 1))
    dilated_image = cv2.dilate(binary_correct, kernel, iterations=1)
    # 找轮廓
    contours, _ = cv2.findContours(dilated_image, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    processed_roi_content = None
    if contours:
        all_points = np.concatenate(contours, axis=0)
        bx, by, bw, bh = cv2.boundingRect(all_points)
        processed_roi_content = binary_correct[by:by + bh, bx:bx + bw]
    centered_roi = np.full((h, w), 255, dtype=np.uint8)  # 255代表白色
    if processed_roi_content is not None:
        content_h, content_w = processed_roi_content.shape
        if content_h <= h and content_w <= w:
            # 计算居中粘贴的位置，放到中间
            start_y = (h - content_h) // 2
            start_x = (w - content_w) // 2
            paste_area = centered_roi[start_y:start_y + content_h, start_x:start_x + content_w]
            paste_area[processed_roi_content == 255] = 0
        else:
            logger.warning(f"Content for asset '{asset.name}' is larger than ROI. Skipping centering.")
            # 内容过大，直接使用原始二值图的反转作为结果
            centered_roi = cv2.bitwise_not(binary_correct)
    else:
        logger.warning(f"No content found in ROI for asset: {asset.name}. ROI will be blank.")
    processed_roi_bgr = cv2.cvtColor(centered_roi, cv2.COLOR_GRAY2BGR)
    image_copy[y:y + h, x:x + w] = processed_roi_bgr
    return image_copy


class LimitTimeOut(Exception):
    pass


class LimitCountOut(Exception):
    pass


class StateMachine(BaseTask):
    run_idx: int = 0  # 当前爬塔类型
    _count_map = None

    @cached_property
    def conf(self) -> GeneralClimb:
        return self.config.model.activity_shikigami

    @property
    def climb_type(self) -> str:
        if self.run_idx >= len(self.conf.general_climb.run_sequence_v):
            return self.conf.general_climb.run_sequence_v[-1]
        return self.conf.general_climb.run_sequence_v[self.run_idx]

    @property
    def count_map(self) -> dict[str, int]:
        """
        :return: key: climb type, value: run count
        """
        if not getattr(self, "_count_map", None):
            self._count_map = {climb_type: 0 for climb_type in self.conf.general_climb.run_sequence_v}
        return self._count_map

    # ----------------------------------------------------
    def put_status(self):
        """
        更新全局状态
        """

        def get_count(self) -> int:
            return self.count_map[self.climb_type]

        def get_limit(self) -> int:
            limit = getattr(self.conf.general_climb, f'{self.climb_type}_limit', 0)
            return 0 if not limit else limit

        # 超过运行时间
        if self.limit_time is not None and datetime.now() - self.start_time >= self.limit_time:
            logger.info(f"Climb type {self.climb_type} time out")
            raise LimitTimeOut
        # 次数达到限制
        if get_count(self) >= get_limit(self):
            logger.info(f"Climb type {self.climb_type} count limit reached")
            raise LimitCountOut

    def switch_next(self):
        """
        切换下一种爬塔类型
        :return: True 切换成功 or False
        """
        self.run_idx += 1
        if self.run_idx >= len(self.conf.general_climb.run_sequence_v):
            logger.info('All climbing activities have been completed')
            return False
        # 切换爬塔类型了, 恢复所有状态
        self.current_count = 0
        logger.hr(f'Climb switch to {self.climb_type}', 2)
        return True


class ScriptTask(StateMachine, GameUi, BaseActivity, SwitchSoul, ActivityShikigamiAssets):
    """
    更新前请先看 ./README.md
    """

    def ui_page_appear(self, page, skip_first_screenshot=True, interval=None):
        # 庭院皮肤更换后通用庭院标志可能失效，当期活动入口也可确认庭院。
        self.maybe_screenshot(skip_first_screenshot)
        if page is game.page_main and self.appear(self.I_SHI):
            return True
        return super().ui_page_appear(page, skip_first_screenshot=True, interval=interval)

    def _handle_daily_supply(self, skip_first_screenshot: bool = True) -> bool:
        """处理每日进入活动时连续出现的补给与奖励弹窗。"""
        self.maybe_screenshot(skip_first_screenshot)
        handled = False

        if self.appear(self.I_DAYLY_REWARD):
            logger.hr('Handle daily activity supply', 2)
            while self.appear(self.I_DAYLY_REWARD):
                self.random_reward_click()
                self.screenshot()
            handled = True

            # 奖励动画结束后才会出现补给总览的关闭按钮。
            wait_exit = Timer(5).start()
            while not wait_exit.reached() and not self.appear(self.I_RED_EXIT2):
                self.screenshot()

        if self.appear(self.I_RED_EXIT2):
            self.ui_click_until_disappear(self.I_RED_EXIT2, interval=1)
            handled = True

        if handled:
            # 弹窗消失不代表主页动画已经稳定；在此期间禁止通用未知页逻辑点击左上返回。
            self.wait_until_appear(
                self.I_TO_BATTLE_MAIN,
                skip_first_screenshot=True,
                wait_time=5
            )

        return handled

    def try_close_unknown_page(self, skip_screenshot: bool = True):
        """处理页面导航期间遮挡活动页面的补给或战斗奖励弹窗。"""
        if self._handle_daily_supply(skip_first_screenshot=skip_screenshot):
            logger.info('Daily activity supply popup handled')
            return True
        if self.appear(self.I_GET_AWARD):
            logger.info('Activity reward popup handled during page recovery')
            self.random_reward_click(exclude_click=[self.C_RANDOM_TOP, self.C_RANDOM_LEFT])
            return True
        return super().try_close_unknown_page(skip_screenshot=True)

    def run(self) -> None:
        self.limit_time: timedelta = self.conf.general_climb.limit_time_v
        self.battle_start_failed = False
        #
        for index, climb_type in enumerate(self.conf.general_climb.run_sequence_v):
            self.run_idx = index
            if climb_type != 'pass':
                logger.warning(f'版本活动(牌中幻境)仅适配活动体力爬塔 pass，跳过 {climb_type}')
                continue
            # 新版本活动的页面导航由 _run_pass 内的 enter_va_prep 完成,
            # 这里不再跳转旧活动主页面 page_climb_act。
            self.ui_get_current_page()
            self._handle_daily_supply(skip_first_screenshot=False)
            try:
                method_func = getattr(self, f'_run_{climb_type}')
                method_func()
            except LimitCountOut as e:
                self.ui_get_current_page(False)
                self.ui_goto(game.page_va_map if climb_type == 'pass' else game.page_climb_act)
            except LimitTimeOut as e:
                break
            finally:
                # 切换下一个爬塔类型
                self.switch_next()

        # 返回庭院
        logger.hr("Exit Shikigami", 2)
        self.ui_get_current_page(False)
        self.ui_goto(game.page_main)
        if self.conf.general_climb.active_souls_clean:
            self.set_next_run(task='SoulsTidy', success=False, finish=False, target=datetime.now())
        # 开战失败时向调度器报失败(失败间隔), 与票用完/次数达标的成功收尾区分。
        self.set_next_run(task="ActivityShikigami", success=not self.battle_start_failed)
        raise TaskEnd

    def _run_pass(self):
        """
            版本活动(牌中幻境)活动体力爬塔, 更新前请先看 ./README.md
            庭院进入一直到阵容(准备)界面, 按配置只切换一次御魂;
            每轮检查门票数量、阵容锁定, 之后点击挑战进入正常循环;
            点击探索条目后只会是准备界面或"是否前往下一层?"弹窗二者之一:
            弹窗时确认并领取奖励后重新点击探索条目; 直到挑战次数达到
            pass_limit 或门票数为 0 结束。
        """
        logger.hr(f'Start run climb type PASS', 1)
        self.enter_va_prep()
        # 切换御魂在本次任务内只完成一次: 进入准备界面后按配置切换并回到准备界面,
        # 之后每场战斗不再重复切换。
        self.switch_soul(self.I_VA_SHISHENLU, self.I_VA_FIRE_BUTTON)
        ocr_limit_timer = Timer(1).start()
        while 1:
            self.screenshot()
            self.put_status()
            # --------------------------------------------------------------
            if (self.appear_then_click(self.I_UI_CONFIRM, interval=0.5)
                    or self.appear_then_click(self.I_UI_CONFIRM_SAMLL, interval=0.5)):
                continue
            if self.ui_reward_appear_click():
                continue
            # 战斗返回后可能停留在准备界面或回到地图; 在地图时点击探索条目重进。
            # 准备界面识别用挑战按钮: 左上角标题每层会变(如"战斗事件"), 不可靠。
            if self.appear(self.I_VA_CLIMB_ENTRY) and not self.appear(self.I_VA_FIRE_BUTTON):
                # 每次战斗结束回到地图后先做全地图道具检测并领取(宝箱+渡鸦), 再点击
                # 探索条目; 下一层确认后的宝箱弹窗只是最终兜底。
                self.collect_map_baoxiang()
                self.collect_map_niao()
                if not self.enter_climb_prep_from_map():
                    logger.warning('地图界面未能重新进入准备界面')
                continue
            if not self.appear(self.I_VA_FIRE_BUTTON):
                continue
            if not ocr_limit_timer.reached():
                continue
            ocr_limit_timer.reset()
            # 1. 检查门票数量, 为 0 等待下次运行
            remain_tickets = self.check_tickets_enough()
            if remain_tickets <= 0:
                logger.warning('No tickets left, wait for next time')
                break
            # 2. 检查阵容锁定, 未锁定自动锁定
            self.lock_team(self.conf.general_battle)
            # 3. 点击挑战, 进入正常战斗循环(御魂已在循环前切换一次)
            if self.conf.general_climb.random_sleep:
                random_sleep(probability=0.2)
            if not self.start_battle():
                logger.warning('活动体力爬塔未能进入战斗，停止当前爬塔模式')
                # 开战失败与票用完/次数达标记为不同结果: 上报调度器为失败。
                self.battle_start_failed = True
                break

        self.ui_get_current_page(False)
        self.ui_goto(game.page_va_map)

    def enter_va_prep(self):
        """庭院 → 版本活动主页 → 牌中幻境地图 → 精英战斗准备界面(阵容界面)。"""
        self.ui_get_current_page()
        for dest, name in ((game.page_main, '庭院'),
                           (game.page_va_hub, '版本活动主页, 请检查庭院右侧活动栏可见版本活动入口'),
                           (game.page_va_map, '牌中幻境地图')):
            if not self._goto_with_retry(dest, timeout=60):
                raise GameStuckError(f'无法进入{name}')
        if not self.enter_climb_prep_from_map():
            raise GameStuckError('无法进入精英战斗准备界面')
        if not self.wait_until_appear(self.I_VA_FIRE_BUTTON, wait_time=8):
            raise GameStuckError('已进入精英战斗准备界面, 但未识别到挑战按钮')

    def enter_climb_prep_from_map(self, retries=2):
        """地图界面点击探索条目进入准备界面。
        条目行位置在不同会话间会上下漂移, 且页面链接的随机点击点可能落在行内
        无效区域, 因此先整行匹配, 再按匹配框派生固定点击点(行尾箭头→行中心)。
        有未领取道具时点击条目会弹宝箱提示, 取消后立刻拾取宝箱+渡鸦再重试;
        全程有限重试, 不做自我递归, 避免与取消按钮无限互点。"""
        for attempt in range(retries + 1):
            if not self.wait_until_appear(self.I_VA_CLIMB_ENTRY, wait_time=10):
                continue
            # 弹窗不会自行关闭: 在屏时直接按类型处理(确定/取消/领道具),
            # 处理完回到循环重新识别条目后再点击。
            if (self.appear(self.I_GO_TO_NEXT_LAYER) or self.appear(self.I_NEXT_LAYER_GET_REWARD)
                    or self.appear(self.I_BAOXIANG_REWARD)):
                if not self.handle_visible_popup():
                    logger.warning('Popup handling failed, abort climb entry retry')
                    return False
                continue
            x, y, w, h = self.I_VA_CLIMB_ENTRY.roi_front
            points = [(x + w - 12, y + h // 2), (x + w // 2, y + h // 2)]
            for cx, cy in points:
                self.device.click(x=int(cx), y=int(cy), control_name='ACTIVITY_VA_CLIMB_ENTRY')
                # 点击探索条目后只会是准备界面或弹窗(下一层/宝箱)二者之一:
                # 等先出现的那个再分支处理。
                outcome = self.wait_battle_or_next_layer(wait_time=3)
                if outcome in ('popup', 'baoxiang'):
                    # 处理弹窗并拾取地图道具后, 跳出点位循环重新识别条目,
                    # 不再点同一条目的第二个缓存坐标。
                    if not self.handle_visible_popup():
                        return False
                    break
                if outcome == 'battle':
                    return True
            logger.warning('点击探索条目未进入准备界面, 重试')
        # 兜底: 有限重试都失败时最后做一次全地图道具拾取(宝箱+渡鸦)并直接返回,
        # 由上层主循环决定是否继续, 禁止递归调用自身造成死循环。
        self.collect_map_baoxiang()
        self.collect_map_niao()
        return False

    def wait_battle_or_next_layer(self, wait_time: float = 3) -> str:
        """点击探索条目后只会是战斗(准备)界面或弹窗(是否前往下一层/还有未领取
        宝箱)二者之一: 等待先出现的那个并返回标识; 等待时间内都未识别到则
        返回 None, 由上层重试点击。

        :return: 'battle' 准备界面, 'popup' 下一层弹窗, 'baoxiang' 宝箱弹窗,
            None 未识别到。
        """
        timer = Timer(wait_time).start()
        while not timer.reached():
            self.screenshot()
            if self.appear(self.I_VA_FIRE_BUTTON):
                return 'battle'
            if self.appear(self.I_GO_TO_NEXT_LAYER):
                return 'popup'
            if self.appear(self.I_BAOXIANG_REWARD):
                return 'baoxiang'
            sleep(0.5)
        return None

    def handle_visible_popup(self) -> bool:
        """按当前可见弹窗类型分发处理:
        - "是否前往下一层?"弹窗: 点击确定, 之后只会是下一层奖励弹窗或
          "还有未领取宝箱"弹窗二者之一(宝箱时取消并领取地图宝箱+渡鸦);
        - "还有未领取宝箱"弹窗(开局点击探索条目也可能直接弹出): 点击取消
          回到地图领取宝箱+渡鸦;
        - 下一层奖励弹窗: 随机周围区域点击关闭。
        处理完成后等待弹窗关闭确认回到地图; 点击失败或等待超时返回 False。

        :return: True 表示已处理且弹窗已关闭。
        """
        self.screenshot()
        if self.appear(self.I_GO_TO_NEXT_LAYER):
            logger.info('Next layer popup detected, click confirm')
            if not self.appear_then_click(self.I_NEXT_LAYER_COMFIRM, interval=1):
                logger.warning('Next layer confirm button not detected, click failed')
                return False
            outcome = self.wait_next_layer_result(wait_time=5)
            if outcome == 'baoxiang':
                logger.info('Baoxiang popup detected, click cancel and collect chests')
                if not self.appear_then_click(self.I_BAOXIANG_QUXIAO, interval=1):
                    logger.warning('Baoxiang cancel button not detected, click failed')
                    return False
                self.collect_map_baoxiang()
                self.collect_map_niao()
            elif outcome == 'reward':
                logger.info('Next layer reward popup detected, random click to collect')
                self.random_reward_click(exclude_click=[self.C_RANDOM_TOP, self.C_RANDOM_LEFT])
            else:
                logger.warning('Next layer result popup not detected, popup handling failed')
                return False
        elif self.appear(self.I_BAOXIANG_REWARD):
            logger.info('Baoxiang popup detected, click cancel and collect chests/niao')
            if not self.appear_then_click(self.I_BAOXIANG_QUXIAO, interval=1):
                logger.warning('Baoxiang cancel button not detected, click failed')
                return False
            self.collect_map_baoxiang()
            self.collect_map_niao()
        elif self.appear(self.I_NEXT_LAYER_GET_REWARD):
            logger.info('Next layer reward popup visible, random click to collect')
            self.random_reward_click(exclude_click=[self.C_RANDOM_TOP, self.C_RANDOM_LEFT])
        closed = self.wait_popup_closed()
        self.screenshot()
        return closed

    def wait_popup_closed(self, wait_time: float = 5) -> bool:
        """等待下一层弹窗/下一层奖励弹窗/宝箱弹窗消失, 确认已回到地图。"""
        timer = Timer(wait_time).start()
        while not timer.reached():
            self.screenshot()
            if (not self.appear(self.I_GO_TO_NEXT_LAYER)
                    and not self.appear(self.I_NEXT_LAYER_GET_REWARD)
                    and not self.appear(self.I_BAOXIANG_REWARD)):
                return True
            sleep(0.5)
        logger.warning('Next layer popup still visible after handling')
        return False

    def wait_next_layer_result(self, wait_time: float = 5) -> str:
        """确认前往下一层后只会是下一层奖励弹窗或"还有未领取宝箱"弹窗二者之一:
        等待先出现的那个并返回标识; 等待时间内都未识别到则返回 None。"""
        timer = Timer(wait_time).start()
        while not timer.reached():
            self.screenshot()
            if self.appear(self.I_BAOXIANG_REWARD):
                return 'baoxiang'
            if self.appear(self.I_NEXT_LAYER_GET_REWARD):
                return 'reward'
            sleep(0.5)
        return None

    def find_map_item(self, rule):
        """在整块地图区域匹配道具模板(宝箱/渡鸦), 返回点击坐标; 未识别到返回 None。"""
        bx, by, bw, bh = rule.roi_back
        source = self.device.image[by:by + bh, bx:bx + bw]
        mat = rule.image
        if source.shape[0] < mat.shape[0] or source.shape[1] < mat.shape[1]:
            return None
        res = cv2.matchTemplate(source, mat, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        if max_val < rule.threshold:
            return None
        return bx + max_loc[0] + mat.shape[1] // 2, by + max_loc[1] + mat.shape[0] // 2

    def collect_map_baoxiang(self, max_round: int = 8) -> int:
        """全地图识别未领取宝箱并逐个点击, 每次点击后等待"宝箱弹窗奖励"并用
        随机周围区域点击关闭; 直到地图上没有宝箱或奖励弹窗无结果为止。
        调用点: 每次战斗结束回到地图后(常规领取), 以及取消宝箱弹窗兜底路径。"""
        collected = 0
        for _ in range(max_round):
            self.screenshot()
            loc = self.find_map_item(self.I_TATAL_MAP_BAOXIANG)
            if loc is None:
                break
            self.device.click(x=loc[0], y=loc[1], control_name='MAP_BAOXIANG')
            collected += 1
            if not self.wait_until_appear(self.I_GET_BAOXIANG_TANGCHUANG, wait_time=3):
                logger.warning('Baoxiang clicked but no reward popup detected, stop collecting')
                break
            self.random_reward_click(exclude_click=[self.C_RANDOM_TOP, self.C_RANDOM_LEFT])
            sleep(0.8)
        logger.info(f'Map baoxiang collected: {collected}')
        return collected

    def find_map_niao(self):
        """在整块地图区域识别待拾取渡鸦: 用鸟头/金眼/胸爪轮廓掩码做 RGB 零均值
        归一化互相关, 掩码外背景(格子/雾气/弹窗变暗)不参与计算, 避开翅膀扇动。
        返回鸟身点击坐标; 未识别到返回 None。"""
        rule = self.I_TATAL_MAP_NIAO
        bx, by, bw, bh = rule.roi_back
        mat = rule.image
        th, tw = mat.shape[:2]
        # 相对模板 (67x70) 的鸟身多边形: 喙尖->头顶->背->下翼/尾->胸腹->爪->胸->喙下
        poly = np.array([(33, 11), (36, 6), (42, 2), (50, 4), (55, 8), (60, 18),
                         (tw - 1, 26), (tw - 1, 35), (59, 35), (56, 39), (55, 54),
                         (51, 54), (49, 40), (44, 32), (39, 24), (35, 16), (33, 13)],
                        dtype=np.int32)
        mask = cv2.fillPoly(np.zeros((th, tw), dtype=np.uint8), [poly], 255)
        mask = cv2.erode(mask, np.ones((2, 2), dtype=np.uint8))
        m = (mask > 0).astype(np.float32)
        n = float(m.sum())

        def ncc_1ch(img_c, tpl_c):
            im = img_c.astype(np.float32) - 128.0
            tp = tpl_c.astype(np.float32)
            sum_i = cv2.matchTemplate(im, m, cv2.TM_CCORR)
            sum_i2 = cv2.matchTemplate(im * im, m, cv2.TM_CCORR)
            sum_it = cv2.matchTemplate(im, tp * m, cv2.TM_CCORR)
            sum_t = float((tp * m).sum())
            sum_t2 = float((tp * tp * m).sum())
            mean_i = sum_i / n
            mean_t = sum_t / n
            cov = sum_it - n * mean_i * mean_t
            var_i = sum_i2 - n * mean_i * mean_i
            var_t = max(sum_t2 - n * mean_t * mean_t, 1e-6)
            var_i = np.where(var_i < 2.0, 0.0, var_i)
            return np.where(var_i > 0, cov / np.sqrt(np.maximum(var_i, 1e-6) * var_t), 0.0)

        for _ in range(2):
            self.screenshot()
            source = self.device.image[by:by + bh, bx:bx + bw]
            if source.shape[0] < th or source.shape[1] < tw:
                return None
            res = sum(ncc_1ch(source[:, :, c], mat[:, :, c]) for c in range(3)) / 3.0
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            if max_val >= rule.threshold:
                logger.info(f'Map niao matched: score={max_val:.3f} at '
                            f'({bx + max_loc[0]}, {by + max_loc[1]})')
                return bx + max_loc[0] + tw // 2, by + max_loc[1] + th // 2
            sleep(0.5)
        return None

    def collect_map_niao(self, max_round: int = 8) -> int:
        """全地图识别待拾取渡鸦道具并逐个点击。点击后触发领取奖励的随机点击:
        随机点击后检查是否回到探索(地图)界面, 回到则本次拾取结束; 若仍停留在
        奖励/弹窗等界面则继续随机点击直到回到探索界面或达到轮数上限。"""
        collected = 0
        for _ in range(max_round):
            loc = self.find_map_niao()
            if loc is None:
                break
            logger.info(f'Click map niao at {loc}')
            self.device.click(x=loc[0], y=loc[1], control_name='MAP_NIAO')
            collected += 1
            for _ in range(max_round):
                sleep(0.8)
                self.screenshot()
                self.random_reward_click(exclude_click=[self.C_RANDOM_TOP, self.C_RANDOM_LEFT])
                sleep(0.5)
                self.screenshot()
                if self.appear(self.I_VA_CLIMB_ENTRY) and not self.appear(self.I_GO_TO_NEXT_LAYER) \
                        and not self.appear(self.I_BAOXIANG_REWARD) and not self.appear(self.I_NEXT_LAYER_GET_REWARD):
                    break
        logger.info(f'Map niao collected: {collected}')
        return collected

    def _goto_with_retry(self, dest, timeout=60, retries=1):
        """goto 失败时关闭未知弹窗并重试一次, 避免框架未知页盲点造成来回切换。"""
        for _ in range(retries + 1):
            if self.ui_goto(dest, timeout=timeout):
                return True
            logger.warning(f'goto {dest} failed, close unknown page and retry')
            self.try_close_unknown_page()
            self.ui_get_current_page()
        return False

    def _run_ap(self):
        """
            更新前请先看 ./README.md
        """
        logger.hr(f'Start run climb type AP')
        self.enter_climb_challenge()
        self.switch_soul(self.I_SHISHENLU, self.I_FIRE_BUTTON)
        self.switch_climb_mode_in_game('ap')

        ocr_limit_timer = Timer(1).start()
        while 1:
            self.screenshot()
            self.put_status()
            # --------------------------------------------------------------
            if not ocr_limit_timer.reached():
                continue
            ocr_limit_timer.reset()
            if not self.appear(self.I_FIRE_BUTTON):
                continue
            self.switch_climb_mode_in_game(self.climb_type)
            #  --------------------------------------------------------------
            self.lock_team(self.conf.general_battle)
            remain_tickets = self.check_tickets_enough()
            if remain_tickets <= 0:
                logger.warning(f'No tickets left, wait for next time')
                break
            if not self.switch_timesx5(remain_tickets):
                raise GameStuckError('体力五倍模式未确认，停止点击挑战')
            if self.conf.general_climb.random_sleep:
                random_sleep(probability=0.2)
            if self.start_battle():
                continue
            logger.warning('体力模式未能进入战斗，停止当前爬塔模式')
            break

        self.ui_click(self.I_UI_BACK_YELLOW, stop=self.I_TO_BATTLE_MAIN, interval=1)

    def _run_boss(self):
        """
        更新前请先看 ./README.md
        """
        logger.hr(f'Start run climb type BOSS')

        self.ui_clicks([self.I_TO_BATTLE_BOSS],
                       stop=self.I_CHECK_BATTLE_BOSS, interval=1)


        while 1:
            self.screenshot()
            self.put_status()
            # --------------------------------------------------------------
            if not self.ocr_appear(self.O_FIRE):
                self.appear_then_click(self.I_CHECK_BATTLE_BOSS, interval=4)
                continue

            if self.conf.general_climb.random_sleep:
                random_sleep(probability=0.2)
            if self.start_battle():
                continue
            logger.warning('Boss 模式未能进入战斗，停止当前爬塔模式')
            break

        self.ui_click(self.I_UI_BACK_YELLOW, stop=self.I_TO_BATTLE_BOSS, interval=1)

    def _run_ap100(self):
        """
        更新前请先看 ./README.md
        """
        logger.hr(f'Start run climb type AP100')

    def start_battle(self) -> bool:
        """点击挑战并运行通用战斗。

        :return: True 表示已进入并处理战斗；False 表示多次点击后仍未进入战斗。
        """
        fire_button = self.I_VA_FIRE_BUTTON if self.climb_type == 'pass' else self.I_FIRE_BUTTON
        click_times, max_times = 0, random.randint(4, 8)
        timeout = Timer(30).start()
        while 1:
            self.screenshot()
            if self.is_in_battle(False):
                break
            if self.climb_type == 'pass' and self.appear(self.I_BATTLE_FIRE_MAIN):
                return False
            if timeout.reached() or click_times >= max_times:
                logger.warning(f'Climb {self.climb_type} cannot enter after {click_times} attempts')
                return False
            if (self.appear_then_click(self.I_UI_CONFIRM_SAMLL, interval=1) or
                    self.appear_then_click(self.I_UI_CONFIRM, interval=1) ):
                continue
            if self.appear_then_click(fire_button, interval=2):
                click_times += 1
                logger.info(f'Try click fire, remain times[{max_times - click_times}]')
                continue
        # 运行战斗
        self.run_general_battle(config=self.get_general_battle_conf())
        return True

    def battle_wait(self, random_click_swipt_enable: bool) -> bool:
        # 通用战斗结束判断
        self.device.stuck_record_add("BATTLE_STATUS_S")
        self.device.click_record_clear()
        logger.info(f"Start {self.climb_type} battle process")
        self.count_map[self.climb_type] = self.current_count
        for btn in (self.C_RANDOM_LEFT, self.C_RANDOM_RIGHT, self.C_RANDOM_TOP, self.C_RANDOM_BOTTOM):
            btn.name = "BATTLE_RANDOM"
        ok_cnt, max_retry = 0, 8
        real_battle_seen = False
        idle_cnt = 0
        while 1:
            sleep(random.uniform(0.5, 1.5))
            self.screenshot()
            if self.appear(self.I_BATTLE_FIRE_MAIN):
                if not real_battle_seen and ok_cnt == 0:
                    self.current_count = max(0, self.current_count - 1)
                    self.count_map[self.climb_type] = self.current_count
                logger.info('Activity area completed, returned to map')
                self.device.stuck_record_clear()
                return True
            # 新版牌中幻境地图没有旧的战斗火主图标: 用探索条目(且不在准备界面)
            # 识别战斗结束回到地图, 否则会在地图上死等到卡死 watchdog 报错。
            if (self.climb_type == 'pass' and self.appear(self.I_VA_CLIMB_ENTRY)
                    and not self.appear(self.I_VA_FIRE_BUTTON)):
                if not real_battle_seen:
                    # 未真正开战就退回地图: 没有消耗门票, 不能占用挑战次数。
                    self.current_count = max(0, self.current_count - 1)
                    self.count_map[self.climb_type] = self.current_count
                    logger.warning('Activity battle did not start, returned to map, count rolled back')
                logger.info('Activity area completed, returned to map')
                self.device.stuck_record_clear()
                return True
            # 达到最大重试次数则直接交给上层处理
            if ok_cnt > max_retry:
                break
            # 点击准备后游戏偶尔不会真正开战。通用战斗会在此时进入等待
            # 结果的流程，因此仅在活动任务内补充开战阶段的恢复处理。
            if ok_cnt == 0:
                if self.is_in_real_battle(False):
                    real_battle_seen = True
                elif self.is_in_prepare(False):
                    if self.appear_then_click(self.I_PREPARE_HIGHLIGHT, interval=0.8):
                        logger.warning('Activity battle is still preparing, retry prepare')
                    continue
                elif self.appear(self.I_FIRE_BUTTON) or \
                        (self.climb_type == 'pass' and self.appear(self.I_VA_FIRE_BUTTON)):
                    if not real_battle_seen:
                        # 本次没有消耗门票，也不能占用用户配置的挑战次数。
                        self.current_count = max(0, self.current_count - 1)
                        self.count_map[self.climb_type] = self.current_count
                        logger.warning('Activity battle did not start, retry challenge')
                    else:
                        logger.warning('Activity battle returned without reward result')
                    self.device.stuck_record_clear()
                    return True
            # 识别到挑战说明已经退出战斗
            if ok_cnt > 0 and (self.appear(self.I_FIRE_BUTTON) or
                               (self.climb_type == 'pass' and self.appear(self.I_VA_FIRE_BUTTON))):
                logger.info('Activity challenge page restored after battle')
                self.device.stuck_record_clear()
                return True
            # 战斗失败
            if self.appear(self.I_FALSE):
                logger.warning("Battle failed")
                self.ui_click_until_smt_disappear(self.random_reward_click(click_now=False), self.I_FALSE, interval=1.5)
                return False
            # 战斗成功
            if self.appear_then_click(self.I_WIN, interval=2):
                # 新版奖励弹窗可能不再包含旧的通用奖励素材。记录已经出现过
                # 胜利状态，奖励关闭后只要挑战按钮恢复即可结束战斗等待。
                ok_cnt = max(ok_cnt, 1)
                continue
            # 当前活动胜利后会额外弹出“获得奖励”窗口。该窗口不包含通用
            # 战利品素材，必须先点击空白区域关闭，随后才能回到挑战页。
            if self.appear(self.I_GET_AWARD):
                logger.info('Activity reward popup detected')
                self.random_reward_click(exclude_click=[self.C_RANDOM_TOP, self.C_RANDOM_LEFT])
                # 弹窗可能一次点击就消失。将奖励阶段直接置为已确认，确保
                # 过渡动画期间仍会继续点击，并最终等待挑战按钮重新出现。
                ok_cnt = max(ok_cnt, 4)
                continue
            # 出现奖励标识，或战利品总览提示“点击屏幕继续”
            # 历史兜底 O_CONTINUE_CLICK 的 OCR 识别暂时屏蔽: 新版奖励弹窗已不再
            # 出现该提示文字, 每轮跑一次 OCR 纯属浪费(见 15:08 日志)。
            if self.appear(self.I_REWARD) or self.appear(self.I_REWARD_PURPLE_SNAKE_SKIN) or \
                    self.appear(self.I_REWARD_GOLD) or self.appear(self.I_REWARD_GOLD_SNAKE_SKIN):
                # or self.appear(self.O_CONTINUE_CLICK)
                self.random_reward_click(exclude_click=[self.C_RANDOM_TOP, self.C_RANDOM_LEFT])
                ok_cnt += 1
                continue
            # 已经不在战斗中了, 且奖励也识别过了, 则随机点击
            # 盲点随机点击暂时屏蔽: 属历史兜底, 并非正常结束战斗的流程; 正常结束
            # 由 I_WIN / I_GET_AWARD / 奖励标识分支关弹窗后等挑战按钮重现返回。
            # 保留计数收敛, 保证本循环仍可按 ok_cnt > max_retry 退出。
            if ok_cnt > 3 and not self.is_in_battle(False):
                # self.random_reward_click(exclude_click=[self.C_RANDOM_TOP, self.C_RANDOM_LEFT])
                self.device.stuck_record_clear()
                ok_cnt += 1
                continue
            # 战斗中随机滑动
            if ok_cnt == 0 and random_click_swipt_enable:
                self.random_click_swipt()
            # 兜底: 离开战斗后在未知界面空转多轮则放弃战斗等待, 交给上层循环
            # 处理, 避免死等到卡死 watchdog 报错重启。
            if self.is_in_battle(False):
                idle_cnt = 0
            else:
                idle_cnt += 1
            if idle_cnt > 25:
                logger.warning('Idle too long on unknown screen after battle, give up battle wait')
                if not real_battle_seen:
                    # 整场没有真正开战: 不能占用用户配置的挑战次数。
                    self.current_count = max(0, self.current_count - 1)
                    self.count_map[self.climb_type] = self.current_count
                self.device.stuck_record_clear()
                return True
        return True

    def switch_soul(self, enter_button: RuleImage, cur_img: RuleImage):
        conf = self.conf.switch_soul_config
        enable_switch = getattr(conf, f"enable_switch_{self.climb_type}", False)
        enable_by_name = getattr(conf, f"enable_switch_{self.climb_type}_by_name", False)
        if not enable_switch and not enable_by_name:
            logger.info(f'Skip switch soul for {self.climb_type}: corresponding switch is disabled')
            return
        logger.hr('Start switch soul', 2)
        conf.validate_switch_soul()
        # 当前活动标题“神威破障”会被宽松的“式神录”OCR误命中，不能把
        # OCR 作为点击入口前的停止条件。先确保入口图片确实被点击并消失，
        # 再等待式神录页面完成加载。
        if not self.wait_until_appear(enter_button, wait_time=5):
            logger.warning('Shikigami records entry not found, skip switching souls')
            return
        self.ui_click_until_disappear(enter_button, interval=1)
        if not self.wait_until_appear(self.O_CHECK_RECORDS_TITLE, wait_time=10):
            logger.warning('Shikigami records page did not appear, skip switching souls')
            return
        if enable_by_name:
            group, team = getattr(conf, f"{self.climb_type}_group_team_name").split(",")
            self.run_switch_soul_by_name(group, team)
        elif enable_switch:
            group_team = getattr(conf, f"{self.climb_type}_group_team")
            self.run_switch_soul(group_team)
        self.ui_click(self.I_UI_BACK_YELLOW, stop=cur_img, interval=1)

    def enter_climb_challenge(self):
        """通过地图点位的边缘特征和平移搜索进入当前开放的挑战页。"""
        self.ui_get_current_page(False)
        if not self.ui_goto(game.page_climb_challenge, timeout=120):
            raise GameStuckError('无法通过地图搜索进入活动挑战页')
        if not self.wait_until_appear(self.I_FIRE_BUTTON, wait_time=8):
            raise GameStuckError('已进入活动挑战页，但未识别到挑战按钮')

    def appear_then_operate(self, target, interval=None, skip_first_screenshot=True):
        if target is BATTLE_NODE:
            return self.search_climb_node()
        return super().appear_then_operate(target, interval, skip_first_screenshot)

    def search_climb_node(self) -> bool:
        """只在地图平移；点击失败后尝试其他点，每次刷新重新提取特征。"""
        timeout = Timer(75).start()
        previous = SEARCH_ROUTE[0]
        for position in SEARCH_ROUTE:
            self.screenshot()
            if self.appear(self.I_FIRE_BUTTON):
                return True
            if timeout.reached():
                break
            if not self.appear(self.I_BATTLE_FIRE_MAIN):
                raise GameStuckError('地图搜索期间离开了磐长故地地图')
            dx, dy = position[0] - previous[0], position[1] - previous[1]
            if dx:
                start, end = ((820, 590), (430, 590)) if dx > 0 else ((430, 590), (820, 590))
            elif dy:
                start, end = ((750, 350), (750, 610)) if dy < 0 else ((750, 610), (750, 350))
            if dx or dy:
                logger.info(f'Search activity map: {position}')
                self.device.swipe(start, end, duration=0.25, control_name='ACTIVITY_MAP_SEARCH')
                sleep(0.6)
                self.screenshot()
                if not self.appear(self.I_BATTLE_FIRE_MAIN):
                    raise GameStuckError('平移后无法确认磐长故地地图')
            previous = position
            # 每轮只保留当前画面的候选，人物移动、节点刷新后重新检测。
            attempted = []
            for _ in range(6):
                if timeout.reached():
                    break
                candidates = [node for node in find_battle_nodes(self.device.image)
                              if all(abs(node[0] - x) + abs(node[1] - y) > 35 for x, y in attempted)]
                if not candidates:
                    break
                x, y, score = candidates[0]
                logger.info(f'Activity node edge match: ({x}, {y}), score={score:.3f}')
                attempted.append((x, y))
                self.device.click(x=x, y=y, control_name='ACTIVITY_MAP_BATTLE_NODE')
                if self.wait_until_appear(self.I_FIRE_BUTTON, wait_time=2):
                    return True
                self.screenshot()
                if not self.appear(self.I_BATTLE_FIRE_MAIN):
                    raise GameStuckError('点击地图点位后进入未知界面')
        raise GameStuckError('地图四向搜索结束，未找到可进入的攻略点位')

    def switch_climb_mode_in_game(self, mode: str = 'ap'):
        # 本期地图挑战只有活动门票，不存在门票/体力切换按钮。
        if mode == 'pass':
            if not self.wait_until_appear(self.I_CLIMB_MODE_PASS, wait_time=5):
                raise GameStuckError('无法确认磐长故地活动门票图标')
            return
        # 版本活动(牌中幻境)没有模式切换按钮, 仅确认精英战斗准备界面。
        if not self.wait_until_appear(self.I_VA_PREP_CHECK, wait_time=5):
            raise GameStuckError('无法确认精英战斗准备界面')

    def lock_team(self, battle_conf: GeneralBattleConfig):
        """
        根据配置判断当前爬塔类型是否锁定阵容, 并执行锁定或解锁
        """
        if self.climb_type == 'pass':
            self._lock_team_va(battle_conf)
            return
        enable_preset = getattr(battle_conf, f"enable_{self.climb_type}_preset", False)
        if not enable_preset:
            logger.info(f'Lock {self.climb_type} team')
            if not self.ui_click(self.I_UNLOCK, stop=self.I_LOCK, interval=1.5, timeout=5):
                raise GameStuckError('无法确认活动阵容已锁定')
            return
        logger.info(f'Unlock {self.climb_type} team')
        if not self.ui_click(self.I_LOCK, stop=self.I_UNLOCK, interval=1.5, timeout=5):
            raise GameStuckError('无法确认活动阵容已解锁')

    def _lock_team_va(self, battle_conf: GeneralBattleConfig):
        """新版 UI 的阵容锁: 准备界面下方菱形图标显示锁定状态;
        未锁定时点击阵容图标切换, 最多重试 3 次, 仍失败则报错停止。"""
        enable_preset = getattr(battle_conf, f'enable_{self.climb_type}_preset', False)
        if enable_preset:
            logger.info('ap preset enabled, skip team lock check')
            return
        if self.appear(self.I_VA_LOCK):
            logger.info('Lock va team: already locked')
            return
        for _ in range(3):
            self.click(self.C_VA_TEAM_LOCK, interval=1.5)
            if self.wait_until_appear(self.I_VA_LOCK, wait_time=2):
                logger.info('Lock va team: locked')
                return
            if self.appear(self.I_VA_UNLOCK):
                logger.warning('va team still shows unlock icon after click')
        raise GameStuckError('无法确认活动阵容已锁定')

    def check_tickets_enough(self) -> int:
        """
        判断当前爬塔门票是否足够
        :return: 当前爬塔类型的剩余门票数量
        """
        logger.hr(f'Check {self.climb_type} tickets')
        fire = self.I_VA_FIRE_BUTTON if self.climb_type == 'pass' else self.I_FIRE_BUTTON
        if not self.wait_until_appear(fire, wait_time=5):
            logger.warning(f'Detect fire fail, try reidentify')
            return 0
        self.screenshot()
        remain_times = 0
        if self.climb_type == 'pass':
            # 门票检测用活动通用位置 O_REMAIN_PASS(准备界面右上角宽窗口)。
            # 旧 va_ticket 窄裁剪曾把 2 误判为 0 导致提前结束, 已弃用。
            remain_times = self.O_REMAIN_PASS.ocr_digit(self.device.image) or 0
            logger.info(f'牌中幻境剩余门票: {remain_times}')
        if self.climb_type == 'ap':
            # 同上: 活动通用门票检测位置。
            remain_times = self.O_REMAIN_PASS.ocr_digit(self.device.image) or 0
            logger.info(f'牌中幻境剩余门票: {remain_times}')
        if self.climb_type == 'boss':
            _, remain_times, _ = self.O_REMAIN_BOSS.ocr_digit_counter(self.device.image)
        if self.climb_type == 'ap100':
            remain_times = self.O_REMAIN_AP100.ocr_digit(self.device.image)
        return remain_times

    def switch_timesx5(self, remain_tickets: int) -> bool:
        """根据配置、5倍挑战券和活动门票数量切换5倍挑战。"""
        if self.climb_type == 'pass':
            # PASS 免费五倍不消耗五倍券，也不操作 AP 的五倍开关。
            enable = self.conf.general_climb.prefer_timesx5 and remain_tickets >= 5
            logger.info(f'磐长故地门票模式: 门票={remain_tickets}, 困难五倍={enable}')
            return self.switch_pass_difficulty(enable)
        remain_timesx5 = self.O_REMAIN_TIMESX5.ocr_digit(self.device.image)
        prefer_timesx5 = self.conf.general_climb.prefer_timesx5
        enable_timesx5 = prefer_timesx5 and remain_timesx5 > 0 and remain_tickets - 5 >= 0
        logger.info(
            f'5x challenge decision: prefer={prefer_timesx5}, '
            f'coupons={remain_timesx5}, tickets={remain_tickets}, enable={enable_timesx5}'
        )

        target = self.I_TIMESX5_TRUE if enable_timesx5 else self.I_TIMESX5_FALSE
        if self.appear(target):
            return True

        current = self.I_TIMESX5_FALSE if enable_timesx5 else self.I_TIMESX5_TRUE
        if not self.appear(current):
            logger.warning('Cannot identify current 5x challenge state')
            return False
        return self.ui_click(current, stop=target, interval=1, timeout=5)

    def switch_pass_difficulty(self, hard: bool) -> bool:
        """两个难度按钮始终都在；通过实际消耗 1/5 张确认选中状态。"""
        target_cost = 5 if hard else 1
        button = self.C_HARD_MODE if hard else self.C_EASY_MODE
        timer = Timer(10).start()
        confirmed = 0
        while not timer.reached():
            self.screenshot()
            if not self.appear(self.I_FIRE_BUTTON) or not self.appear(self.I_CLIMB_MODE_PASS):
                confirmed = 0
                continue
            cost = self.O_CHALLENGE_COST.ocr(self.device.image)
            if cost == target_cost:
                confirmed += 1
                if confirmed >= 2:
                    return True
                continue
            confirmed = 0
            self.click(button, interval=1)
        logger.warning(f'无法确认门票挑战消耗为 {target_cost} 张')
        return False

    def get_general_battle_conf(self) -> tasks.Component.GeneralBattle.config_general_battle.GeneralBattleConfig:
        from tasks.Component.GeneralBattle.config_general_battle import GeneralBattleConfig as gbc
        self.conf.validate_switch_preset()
        enable_preset = getattr(self.conf.general_battle, f'enable_{self.climb_type}_preset', False)
        group, team = getattr(self.conf.switch_soul_config, f'{self.climb_type}_group_team').split(',')
        return gbc(lock_team_enable=not enable_preset,
                   preset_enable=enable_preset,
                   preset_group=group if enable_preset else 1,
                   preset_team=team if enable_preset else 1,
                   green_enable=getattr(self.conf.general_battle, f'enable_{self.climb_type}_green', False),
                   green_mark=getattr(self.conf.general_battle, f'{self.climb_type}_green_mark'),
                   random_click_swipt_enable=getattr(self.conf.general_battle, f'enable_{self.climb_type}_anti_detect',
                                                     False), )

    def random_reward_click(self, exclude_click: list = None, click_now: bool = True) -> RuleClick:
        """
        随机点击
        :param exclude_click: 排除的点击位置
        :param click_now: 是否立即点击
        :return: 随机的点击位置
        """
        options = [self.C_RANDOM_LEFT, self.C_RANDOM_RIGHT, self.C_RANDOM_TOP, self.C_RANDOM_BOTTOM]
        if exclude_click:
            options = [option for option in options if option not in exclude_click]
        target = random.choice(options)
        if click_now:
            self.click(target, interval=1.8)
        return target


if __name__ == '__main__':
    from module.config.config import Config
    from module.device.device import Device

    c = Config('oas1')
    d = Device(c)
    t = ScriptTask(c, d)

    t.run()
