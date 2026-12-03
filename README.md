# 访问请求受理台

使用 Python 3.10 或更新版本，自带标准库即可运行。本地合成数据都写进 SQLite 文件。

这个受理台除了记录“谁的申请获答复”，还能做**接力式更审**：一张借单上的
阅读、提更、补签三种权利可以被分别交接，接收端按自己的在岗资格和接单状态
决定现在能不能真正签出建议单或补签。

## 快速开始

    python3 access_desk.py submit t4 li summaries
    python3 access_desk.py respond t4 mei accepted
    python3 access_desk.py show t4

沿用旧的受理台用法（`submit` / `respond` / `show`）仍然可用。完整命令：

    python3 access_desk.py --help

所有命令把查询或更新结果输出为 JSON；出错时输出 `{"error": ...}` 且退出码为 2。

## 数据模型

- **借单 `request`**：一笔申请，带产品（product）。
- **三种权利 `right_pass`**：
  - `read` 阅读、`update` 提更、`countersign` 补签。
  - 阅读和提更可以被多个持有人同时拥有（例如只把阅读页借给丙）。
  - 补签是**独占**权利：同一时刻最多只能有一个未释放的持有人。
- **持有人 `holding`**：记录每一种权利当前/曾经由谁持有，含交接模式与状态。
  独占补签通过部分唯一索引保证不会“两头同时使用”。
- **交接 `transfer`**：记录每一次移交，标明这次移交的是哪些权利、是否跨机构、
  是普通移交给是上级收回（`recall`）。
- **`claim` / `signature` / `advice` / `update_request` / `correction` / `todo` / `event`**：
  分别记录临时接手请求、实际签出记录、建议单、旧提更、更正、待办和审计流水。

## 交接规则

### 分别移交权利

    python3 access_desk.py desk-add A inst-A --duty jia
    python3 access_desk.py desk-add B inst-B --duty yi
    python3 access_desk.py clerk-add jia A --product summaries
    python3 access_desk.py clerk-add yi B --product summaries
    python3 access_desk.py submit t1 app summaries --desk A --holder jia

    # 甲把补签交给乙，读权留在甲
    python3 access_desk.py transfer t1 countersign jia yi
    # 乙只把阅读借给丙（不交出补签，也不因此获得补签）
    python3 access_desk.py lend-read t1 yi bing

- `transfer` 只移交命令行明确列出的权利；`read`/`update`/`countersign` 用逗号分隔。
- `lend-read` 表示“只转读”：持有人把自己的阅读页延伸给另一名合格审阅人，
  但自己保留原席位，阅读页不携带补签权。
- **每次交接都写明移交的是阅读、提更、补签中的哪些权利**，不会默认整包移交。

### 资格与只读

接收方必须是该产品的合格审阅人（`clerk-add --product` / `qualify`）。
只有阅读页的审阅人**不能**补签——`countersign` 会拒绝并提示其不持有补签权；
即使其人是合格审阅员也是如此。

### 独占补签

同一张借单的补签席位同一时刻只有一个未释放持有人。已签出一次后该席位即用尽，
同一人或他人再次 `countersign` 会被拒绝。这保证一笔独占补签不会被两头同时使用。

### 两次跨机构上限

普通交接如果跨越机构边界，每张借单最多两次。第三次跨机构交接会被拒绝：

    {"error": "ticket has already crossed two institutional hand-offs"}

### 上级收回未兑现的补签

上级柜可以收回**尚未兑现**（尚未签出）的补签席位：

    python3 access_desk.py recall t5 countersign A

收回后原持有人再 `countersign` 会被拒绝。已签出的补签不能被收回。

## 两种交接模式

每张借单在交接近时选择一种模式（`transfer` / `claim` 的 `--mode`）：

### `solo_offline`（单方离线持有）

- 补签承诺可以只有一个离线持有人。该持有人断联时仍能兑现所售承诺
  （`countersign ... --offline`）。
- 正值班的甲想临时接手，需要等原权持有人**确认放回**：

      python3 access_desk.py claim t3 countersign cover yi --mode solo_offline
      # -> {"state": "pending"}  席位仍归乙
      python3 access_desk.py claim-confirm 1 yi   # 乙确认放回后才转移
      python3 access_desk.py claim-reject  1 yi   # 或乙拒绝

- 断联期间，solo 模式下离线持有人的签出是权威的，因此更正可以直接结算。

### `joint_online`（双方在线共议）

- 双方柜都在线时，甲可以在乙忙时立即改领：

      python3 access_desk.py claim t4 countersign cover yi --mode joint_online
      # -> {"state": "confirmed"}  席位立即归 cover

- 任一柜断联时，claim 停在 `pending`。
- 断联期间，涉及双方的更正因为无法查实“到底签出没有”，必须送去待核：

      python3 access_desk.py correction t4 cover --note window
      python3 access_desk.py correction-resolve 1 t4 --desk A --mode joint_online
      # -> {"state": "pending_verification"}
      python3 access_desk.py correction-reconcile t4   # 恢复连接后按实际签出结算

  恢复后若该窗口内确有补签签出则 `verified`，否则 `rejected`。

两种模式都兑现所售承诺，按场景任选其一。

## 接收端：在岗资格、接单暂停与登记位

- 签出前检查在岗资格：`clerk` 必须有对应 product 的 qualification。
- 接收柜可能已暂停接单。暂停后：
  - `countersign` 不再签出，而是留一条待办 `todo`；
  - 已持有的建议单也不能换成**已提交编号**：`submit-advice` 会被拒并留下待办。
- 恢复接单后再 `submit-advice`，才会从该柜该产品的登记位抽号并标记为已提交。

    python3 access_desk.py desk-pause A off     # 暂停
    python3 access_desk.py submit-advice 2      # -> blocked + todo
    python3 access_desk.py desk-pause A on      # 恢复
    python3 access_desk.py submit-advice 2      # -> submitted + registration_no

## 独立核审端

    python3 access_desk.py who t1          # 同一张借单现在谁持什么 + 历史
    python3 access_desk.py outstanding     # 仍在应答的旧提更
    python3 access_desk.py outstanding t1  # 限定某张借单
    python3 access_desk.py corrections     # 未结的更正
    python3 access_desk.py todos A         # 接收端留下的待办
    python3 access_desk.py trace t1        # 完整审计流水

`who` 会分别给出：

- `now_holds`：当前每类权利分别由谁持有；
- `read_page_history`：谁曾拿到过阅读页；
- `countersign_usage`：谁实际用过补签权（含签出的登记号）；
- `history`：按时间排列的交接、claim 与签发记录。

这就能回答“谁曾拿到过读页、谁实际用过补签权”，并解释同一张借单现在
谁持有什么、仍在应答的旧提更是什么。

## 端到端自检

仓库根目录的 `scenario_check.py` 用一份临时数据库跑通全部条款：

    python3 scenario_check.py

覆盖：分开交接、只转读、独占补签不可两用、两次跨机构上限、上级收回、
solo 临时接手需确认、joint 在线即时改领与断联待核、暂停接单留待办、
以及核审端区分“拿到读页”与“实际用过补签”。
