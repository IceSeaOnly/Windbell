import AppKit
import Charts
import Combine
import SQLite3
import SwiftUI

private let root = URL(
  fileURLWithPath: ProcessInfo.processInfo.environment["TRACEQUIET_DATA"] ?? NSHomeDirectory()
    + "/Library/Application Support/TraceQuiet")
private let transient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)

enum DecisionProvider: String, CaseIterable {
  case openai, typesafe
  var title: String { self == .openai ? "OpenAI" : "TypeSafe AI" }
  var model: String { self == .openai ? "gpt-6-luna" : "jev-1.16.0" }
  var key: String { self == .openai ? "OPENAI_API_KEY" : "TYPESAFE_API_KEY" }
  var endpoint: String {
    self == .openai ? "api.openai.com/v1/decisions" : "api.typesafe.ai/v1/systemone"
  }
}

// Both GUI checks use the same credential environment as the native host.
private func localCheck(_ test: Bool, provider: DecisionProvider) -> String {
  let app = root.appendingPathComponent("app")
  let process = Process()
  if test {
    process.executableURL = root.appendingPathComponent("runtime/bin/python")
    process.arguments = [
      "-B", app.appendingPathComponent("host/native.py").path, "--self-test", provider.rawValue,
    ]
  } else {
    process.executableURL = URL(fileURLWithPath: "/bin/sh")
    process.arguments = [
      app.appendingPathComponent("host/with-environment.sh").path, provider.rawValue, "--check",
    ]
  }
  let output = Pipe()
  process.standardOutput = output
  process.standardError = FileHandle.nullDevice
  process.standardInput = FileHandle.nullDevice
  do {
    try process.run()
    let data = output.fileHandleForReading.readDataToEndOfFile()
    process.waitUntilExit()
    if test {
      let result = (try? JSONSerialization.jsonObject(with: data)) as? [String: String]
      if process.terminationStatus == 0, result?["model"] == provider.model {
        return "已收到 " + provider.model + " 的决策结果"
      }
      return result?["error"] ?? "连接验证失败，请检查本地服务"
    }
    return process.terminationStatus == 0 ? "已检测到" : "未检测到"
  } catch { return "本地服务未安装或无法启动" }
}

private enum TrendRange: Int, CaseIterable {
  case hour = 3600
  case day = 86400
  case week = 604800
  var title: String {
    switch self {
    case .hour: return "1 小时"
    case .day: return "24 小时"
    case .week: return "7 天"
    }
  }
  var step: Int {
    switch self {
    case .hour: return 300
    case .day: return 3600
    case .week: return 21600
    }
  }
}
private struct TrendPoint: Identifiable {
  let id: Int
  let hits: Int
}
private struct OverviewData {
  var points: [TrendPoint] = []
  var hits = 0, learned = 0, blocked = 0, allowed = 0, observed = 0, filtered = 0
  var start = 0, end = 0, since = 0
  var cached: Int { blocked + allowed + observed + filtered }
}

private struct Overview: View {
  let data: OverviewData
  @Binding var range: TrendRange
  let openEvents: () -> Void
  @Environment(\.colorScheme) private var scheme
  private var accent: Color {
    scheme == .dark
      ? Color(red: 1, green: 0.63, blue: 0.40) : Color(red: 0.72, green: 0.29, blue: 0.14)
  }
  private func label(_ stamp: Int) -> String {
    let date = Date(timeIntervalSince1970: TimeInterval(stamp))
    return range == .week
      ? date.formatted(.dateTime.month().day()) : date.formatted(date: .omitted, time: .shortened)
  }
  var body: some View {
    VStack(alignment: .leading, spacing: 14) {
      HStack {
        Text("拦截概览").font(.title2.bold())
        Spacer()
        Picker("统计时段", selection: $range) {
          ForEach(TrendRange.allCases, id: \.self) { r in Text(r.title).tag(r) }
        }.pickerStyle(.segmented).labelsHidden().frame(width: 204)
      }
      VStack(alignment: .leading, spacing: 8) {
        HStack(alignment: .lastTextBaseline, spacing: 8) {
          Text(data.hits.formatted()).font(.system(size: 39, weight: .semibold, design: .rounded))
            .monospacedDigit()
          Text("次拦截").foregroundStyle(.secondary)
          Spacer()
          Text("AI 规则 \(data.learned.formatted())  ·  预置规则 \((data.hits-data.learned).formatted())")
            .font(.callout).foregroundStyle(.secondary)
        }
        Chart(data.points.filter { $0.id + range.step > data.since }) { p in
          let x = PlottableValue.value("时段", Double(p.id) + Double(range.step) / 2)
          AreaMark(x: x, y: .value("拦截次数", p.hits))
            .foregroundStyle(
              LinearGradient(
                colors: [accent.opacity(0.22), accent.opacity(0.03)], startPoint: .top,
                endPoint: .bottom)
            )
            .accessibilityHidden(true)
          LineMark(x: x, y: .value("拦截次数", p.hits)).foregroundStyle(accent)
            .lineStyle(StrokeStyle(lineWidth: 2.4, lineCap: .round, lineJoin: .round))
            .accessibilityHidden(true)
          PointMark(x: x, y: .value("拦截次数", p.hits)).foregroundStyle(accent).symbolSize(22)
            .accessibilityLabel(label(p.id)).accessibilityValue("\(p.hits) 次")
        }
        .chartXScale(domain: Double(data.start)...Double(max(data.start + 1, data.end)))
        .chartYScale(domain: 0...max(1, data.points.map(\.hits).max() ?? 0))
        .chartXAxis(.hidden)
        .chartYAxis {
          AxisMarks(position: .leading, values: .automatic(desiredCount: 3)) {
            AxisGridLine(stroke: StrokeStyle(lineWidth: 0.5, dash: [3, 3]))
            AxisValueLabel()
          }
        }
        .frame(minHeight: 90, idealHeight: 118, maxHeight: 172)
        HStack {
          Text(label(data.start))
          Spacer()
          Text("每 \(range.step < 3600 ? "\(range.step/60) 分钟" : "\(range.step/3600) 小时") 汇总")
          Spacer()
          Text("现在")
        }.font(.caption).foregroundStyle(.secondary)
      }.padding(16)
        .background(
          RoundedRectangle(cornerRadius: 12).fill(Color(nsColor: .controlBackgroundColor))
        )
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(.primary.opacity(0.09)))
      HStack(spacing: 12) {
        VStack(alignment: .leading, spacing: 4) {
          Text("有效决策缓存").font(.headline)
          Text(
            "拦截 \(data.blocked)   放行 \(data.allowed)   观察 \(data.observed)   大响应 \(data.filtered)"
          )
          .font(.caption).foregroundStyle(.secondary)
        }
        Spacer()
        Text(data.cached.formatted()).font(.system(size: 25, weight: .medium, design: .rounded))
          .monospacedDigit()
        Text("个").foregroundStyle(.secondary)
      }.padding(.horizontal, 4)
      Divider()
      HStack {
        if data.since > 0 {
          Text(
            "统计始于 "
              + Date(timeIntervalSince1970: TimeInterval(data.since)).formatted(
                .dateTime.month().day().hour().minute())
          )
          .font(.caption).foregroundStyle(.secondary)
        }
        Spacer()
        Button("查看最近拦截", action: openEvents).controlSize(.small)
      }
    }
  }
}

final class History: ObservableObject {
  @Published var events = [[String]]()
  @Published var endpoints = [[String]]()
  @Published var detailed = false
  @Published var cloud = false
  @Published var decisions = [[String]]()
  @Published private(set) var provider: DecisionProvider? = .openai
  @Published var credential = "检测中"
  @Published var testing = false
  @Published var status = ""
  @Published var total = "0"
  @Published var ttlDays = 15
  @Published fileprivate var overview = OverviewData()
  private var db: OpaquePointer?
  init() {
    do {
      try FileManager.default.createDirectory(
        at: root, withIntermediateDirectories: true,
        attributes: [.posixPermissions: 0o700])
    } catch {
      status = error.localizedDescription
      return
    }
    if sqlite3_open(root.appendingPathComponent("history.sqlite3").path, &db) != SQLITE_OK {
      status = "本地记录无法打开"
      return
    }
    sqlite3_busy_timeout(db, 3000)
    sqlite3_exec(
      db, "CREATE TABLE IF NOT EXISTS config(key TEXT PRIMARY KEY,value TEXT NOT NULL)", nil, nil,
      nil)
    detailed = query("SELECT value FROM config WHERE key='detailed'").first?.first == "1"
    cloud = query("SELECT value FROM config WHERE key='cloud'").first?.first == "1"
    provider = storedProvider()
    ttlDays = min(
      365,
      max(1, Int(query("SELECT value FROM config WHERE key='ttlDays'").first?.first ?? "") ?? 15))
  }
  deinit { sqlite3_close(db) }
  private func storedProvider() -> DecisionProvider? {
    DecisionProvider(
      rawValue: query("SELECT value FROM config WHERE key='provider'").first?.first ?? "openai")
  }
  func query(_ sql: String) -> [[String]] {
    var stmt: OpaquePointer?
    guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else { return [] }
    defer { sqlite3_finalize(stmt) }
    var rows = [[String]]()
    while sqlite3_step(stmt) == SQLITE_ROW {
      rows.append(
        (0..<sqlite3_column_count(stmt)).map { i in
          sqlite3_column_text(stmt, i).map { String(cString: $0) } ?? ""
        })
    }
    return rows
  }
  fileprivate func refresh(section: Int, range: TrendRange) {
    switch section {
    case 4:
      let now = Int(Date().timeIntervalSince1970)
      let end = now / 300 * 300 + 300
      let start = end - range.rawValue
      var snapshot = OverviewData()
      snapshot.start = start
      snapshot.end = end
      snapshot.since =
        Int(query("SELECT value FROM config WHERE key='activityStart'").first?.first ?? "") ?? 0
      let rows = query(
        "SELECT (bucket-\(start))/\(range.step)*\(range.step)+\(start), SUM(hits),SUM(learned) FROM activity WHERE bucket>=\(start) AND bucket<\(end) GROUP BY 1"
      )
      var totals: [Int: Int] = [:]
      for row in rows {
        guard let stamp = Int(row[0]), let hits = Int(row[1]), let learned = Int(row[2]) else {
          continue
        }
        totals[stamp] = hits
        snapshot.hits += hits
        snapshot.learned += learned
      }
      snapshot.points = stride(from: start, to: end, by: range.step).map {
        TrendPoint(id: $0, hits: totals[$0] ?? 0)
      }
      for r in query("SELECT state,COUNT(*) FROM endpoints WHERE valid_until>\(now) GROUP BY state")
      {
        let n = Int(r[1]) ?? 0
        switch r[0] {
        case "block": snapshot.blocked = n
        case "keep": snapshot.allowed = n
        case "observe": snapshot.observed = n
        case "filtered": snapshot.filtered = n
        default: break
        }
      }
      overview = snapshot
    case 0:
      events = query(
        "SELECT strftime('%m-%d %H:%M:%S',stamp,'unixepoch','localtime'),site,path,target,method,rule,kind,qty,id FROM events WHERE kind='拦截' ORDER BY stamp DESC,id DESC LIMIT 100"
      )
    case 1:
      endpoints = query(
        """
        SELECT site,origin||path,method,hits,state,CASE WHEN state='pending' AND hits>=3 AND small=0 AND type!='ping'
        AND flags NOT LIKE '%response_upto_4k%' THEN '等待可确认大小的响应' ELSE reason END,
        CASE WHEN valid_until=0 THEN '' WHEN valid_until<=unixepoch() THEN '已到期'
        ELSE strftime('%m-%d %H:%M',valid_until,'unixepoch','localtime')||' 到期' END,id
        FROM endpoints ORDER BY changed DESC,id DESC LIMIT 300
        """)
      total = query("SELECT COUNT(*) FROM endpoints WHERE state='block'").first?.first ?? "0"
    case 3:
      decisions = query(
        "SELECT strftime('%m-%d %H:%M:%S',stamp,'unixepoch','localtime'),task,model,result,receipt FROM decision_calls ORDER BY id DESC LIMIT 100"
      )
    default:
      let current = storedProvider()
      if provider != current {
        provider = current
        check(false)
      }
      status = query("SELECT value FROM config WHERE key='lastError'").first?.first ?? ""
    }
  }
  func check(_ test: Bool) {
    guard let selected = provider else { return }
    if test {
      if testing { return }
      testing = true
      status = ""
    } else {
      credential = "检测中"
    }
    Task {
      let result = await Task.detached { localCheck(test, provider: selected) }.value
      await MainActor.run {
        if test { self.testing = false }
        guard self.provider == selected else { return }
        if test {
          self.status = result
        } else {
          self.credential = result
        }
      }
    }
  }
  func save(provider selected: DecisionProvider? = nil) {
    if let selected, selected == provider { return }
    guard sqlite3_exec(db, "BEGIN IMMEDIATE", nil, nil, nil) == SQLITE_OK else {
      status = "数据库忙，请重试"
      return
    }
    var committed = false
    defer { if !committed { sqlite3_exec(db, "ROLLBACK", nil, nil, nil) } }
    var settings = [
      ("cloud", cloud ? "1" : "0"), ("detailed", detailed ? "1" : "0"),
      ("ttlDays", String(ttlDays)),
    ]
    if let selected {
      // Do not invalidate cached decisions or carry one provider's outage across a switch.
      settings = [("provider", selected.rawValue), ("providerEpoch", UUID().uuidString)]
      let reset = """
        DELETE FROM config WHERE key IN ('lastError','reviewRetryAt','reviewFailures');
        UPDATE endpoints SET next=0 WHERE next>0;
        """
      guard sqlite3_exec(db, reset, nil, nil, nil) == SQLITE_OK else {
        status = "无法切换，请检查本地服务是否已安装"
        return
      }
    }
    for (k, v) in settings {
      var stmt: OpaquePointer?
      guard
        sqlite3_prepare_v2(db, "INSERT OR REPLACE INTO config VALUES(?,?)", -1, &stmt, nil)
          == SQLITE_OK
      else {
        status = "设置写入失败"
        return
      }
      sqlite3_bind_text(stmt, 1, k, -1, transient)
      sqlite3_bind_text(stmt, 2, v, -1, transient)
      let ok = sqlite3_step(stmt) == SQLITE_DONE
      sqlite3_finalize(stmt)
      if !ok {
        status = "设置写入失败"
        return
      }
    }
    committed = sqlite3_exec(db, "COMMIT", nil, nil, nil) == SQLITE_OK
    guard committed else {
      status = "保存失败"
      return
    }
    if let selected {
      provider = selected
      status = "已切换至 " + selected.title
      check(false)
    } else {
      status = "设置已保存"
    }
  }
}
private let stateNames = [
  "block": "已加入拦截", "keep": "保留业务请求", "observe": "继续观察", "pending": "待学习", "filtered": "已筛除大响应",
]
struct ConsoleView: View {
  @Environment(\.openWindow) private var openWindow
  let registerWindow: (OpenWindowAction) -> Void
  private static let logo = Bundle.main.url(forResource: "ChimeMark", withExtension: "png").flatMap
  { NSImage(contentsOf: $0) }
  @StateObject private var history = History()
  @State private var section = CommandLine.arguments.contains("--model-settings") ? 2 : 4
  @State private var search = ""
  @State private var range: TrendRange = .hour
  @Environment(\.controlActiveState) private var windowState
  @Environment(\.scenePhase) private var scenePhase
  private var viewing: Bool { windowState == .key && scenePhase == .active }
  private var settings: some View {
    Form {
      Section("决策服务") {
        Picker(
          "服务商",
          selection: Binding(
            get: { history.provider },
            set: { if let next = $0 { history.save(provider: next) } })
        ) {
          if history.provider == nil { Text("请选择").tag(nil as DecisionProvider?) }
          ForEach(DecisionProvider.allCases, id: \.self) { p in
            Text(p.title).tag(Optional(p))
          }
        }
        .pickerStyle(.segmented).disabled(history.testing)
        if let provider = history.provider {
          LabeledContent("决策模型", value: provider.model)
          LabeledContent("调用接口", value: provider.endpoint)
          LabeledContent(provider.key, value: history.credential)
          HStack(spacing: 12) {
            Button(history.testing ? "正在验证…" : "用合成样本验证连接") { history.check(true) }
              .disabled(history.testing)
            Text(history.status).font(.callout).fixedSize(horizontal: false, vertical: true)
          }
        }
        Text(
          history.cloud
            ? "切换立即生效。待处理和新增的脱敏样本只发给所选服务商，已有决定继续使用。"
            : "只从本机环境变量读取密钥。学习已关闭，验证连接仅发送合成样本。"
        )
        .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
      }
      Section("自主学习") {
        Toggle("自主学习与异常诊断", isOn: $history.cloud).onChange(of: history.cloud) { _ in
          history.save()
        }
        Toggle("向模型提供脱敏接口上下文", isOn: $history.detailed).onChange(of: history.detailed) { _ in
          history.save()
        }
        Text("密钥来自本机环境变量。分类和诊断共用所选服务，连接失败时不会自动切换。")
          .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        Text(
          history.detailed
            ? "模型可见接收端域名、脱敏路径、请求字段名和小型 JSON 响应结构。字段值统一替换为星号。"
            : "模型可见计数、资源类型、固定词表内的字段和页面结构计数。域名和路径留在本机。"
        )
        .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
      }
      Section("缓存") {
        Stepper("新决策有效期  \(history.ttlDays) 天", value: $history.ttlDays, in: 1...365)
          .onChange(of: history.ttlDays) { _ in history.save() }
        Text("已有决定沿用各自的到期时间。到期后再次遇到同一接口时复评。")
          .font(.caption).foregroundStyle(.secondary)
      }
    }.formStyle(.grouped).onAppear { history.check(false) }
  }
  @ViewBuilder private func historyRow(_ r: [String]) -> some View {
    VStack(alignment: .leading, spacing: 4) {
      if section == 0 && r.count == 9 {
        HStack {
          Text(r[1]).bold()
          Text(r[2]).lineLimit(1)
          Spacer()
          Text("拦截 ×" + r[7]).foregroundStyle(.secondary)
        }
        Text([r[0], r[4], r[3], "规则 #" + r[5]].joined(separator: "   ")).font(.callout.monospaced())
          .foregroundStyle(.secondary)
      } else if section == 1 && r.count == 8 {
        HStack {
          Text(r[0]).bold()
          Spacer()
          Text(stateNames[r[4]] ?? r[4]).foregroundStyle(.secondary)
        }
        Text(r[2] + "  " + r[1]).font(.callout.monospaced())
        let note = ["观察 " + r[3] + " 次", r[5], r[6]].filter { !$0.isEmpty }.joined(
          separator: "  ·  ")
        Text(note).font(.caption).foregroundStyle(.secondary)
      }
    }.padding(.vertical, 4).textSelection(.enabled)
  }
  @ViewBuilder private var records: some View {
    HStack {
      TextField("按网站、页面或接口筛选", text: $search).textFieldStyle(.roundedBorder)
      if section == 0 { Text("最近 100 条").font(.caption).foregroundStyle(.secondary) }
      if section == 1 { Text("已学习拦截 " + history.total).foregroundStyle(.secondary) }
    }
    let rows = (section == 0 ? history.events : history.endpoints).filter {
      search.isEmpty || $0.joined(separator: " ").localizedCaseInsensitiveContains(search)
    }
    if rows.isEmpty {
      Spacer()
      Text(search.isEmpty ? (section == 0 ? "还没有拦截记录" : "还没有学习样本") : "没有匹配的记录")
        .foregroundStyle(.secondary).frame(maxWidth: .infinity)
      Spacer()
    } else {
      List(rows, id: \.last) { r in historyRow(r) }.listStyle(.inset)
    }
  }
  var body: some View {
    VStack(alignment: .leading, spacing: 16) {
      HStack {
        if let logo = Self.logo {
          Image(nsImage: logo).resizable().scaledToFit().frame(width: 32, height: 32)
            .accessibilityHidden(true)
        }
        Text("风铃").font(.title2.bold())
        Spacer()
        Button {
          history.refresh(section: section, range: range)
        } label: {
          Image(systemName: "arrow.clockwise")
        }.help("刷新记录")
      }
      Picker("视图", selection: $section) {
        Text("概览").tag(4)
        Text("最近拦截").tag(0)
        Text("学习记录").tag(1)
        Text("模型决策").tag(3)
        Text("模型设置").tag(2)
      }.pickerStyle(.segmented).labelsHidden()
      if section == 4 {
        Overview(data: history.overview, range: $range) { section = 0 }
        Spacer(minLength: 0)
      } else if section == 2 {
        settings
      } else if section == 3 {
        if history.decisions.isEmpty {
          Spacer()
          Text("还没有决策调用记录").frame(maxWidth: .infinity)
          Text("遇到新的请求模式或报告页面异常时，会在这里显示模型返回的结果。")
            .font(.callout).foregroundStyle(.secondary).frame(maxWidth: .infinity)
          Spacer()
        } else {
          List(Array(history.decisions.enumerated()), id: \.offset) { _, r in
            VStack(alignment: .leading, spacing: 5) {
              HStack {
                Text(r[1]).bold()
                Spacer()
                Text(r[0]).foregroundStyle(.secondary)
              }
              Text(r[3])
              Text(r[2] + "   " + r[4]).font(.caption.monospaced()).foregroundStyle(.secondary)
            }.padding(.vertical, 3).textSelection(.enabled)
          }.listStyle(.inset)
        }
      } else {
        records
      }
    }.padding(20).frame(minWidth: 620, minHeight: 445)
      .onAppear { registerWindow(openWindow) }
      .task(id: "\(section)/\(range.rawValue)/\(viewing)") {
        guard viewing else { return }
        history.refresh(section: section, range: range)
        guard section == 0 || section == 4 else { return }
        let interval: UInt64 = section == 0 ? 2 : 60
        while !Task.isCancelled {
          do { try await Task.sleep(nanoseconds: interval * 1_000_000_000) } catch { return }
          if NSApp.keyWindow?.occlusionState.contains(.visible) == true {
            history.refresh(section: section, range: range)
          }
        }
      }
  }
}
@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
  private var statusItem: NSStatusItem?
  var openConsole: OpenWindowAction?

  func applicationDidFinishLaunching(_ notification: Notification) {
    let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
    let icon =
      Bundle.main.url(forResource: "ChimeMark", withExtension: "png").flatMap {
        NSImage(contentsOf: $0)
      }
      ?? NSImage(systemSymbolName: "bell", accessibilityDescription: "风铃")
    icon?.size = NSSize(width: 18, height: 18)
    icon?.isTemplate = true
    item.button?.image = icon
    item.button?.toolTip = "风铃"
    item.button?.setAccessibilityLabel("风铃")
    let menu = NSMenu(title: "风铃")
    menu.addItem(withTitle: "打开风铃", action: #selector(showConsole), keyEquivalent: "").target = self
    menu.addItem(.separator())
    menu.addItem(
      withTitle: "退出风铃", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q"
    ).target = NSApp
    item.menu = menu
    statusItem = item
    NSApp.setActivationPolicy(.regular)
    NSApp.activate(ignoringOtherApps: true)
  }

  func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
    sender.setActivationPolicy(.accessory)
    return false
  }

  @objc private func showConsole() {
    NSApp.setActivationPolicy(.regular)
    NSApp.unhide(nil)
    openConsole?(id: "console")
    NSApp.activate(ignoringOtherApps: true)
  }

  func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
    guard openConsole != nil else { return true }
    showConsole()
    return false
  }
}
struct Desktop: App {
  @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate
  var body: some Scene {
    Window("风铃", id: "console") {
      ConsoleView(registerWindow: { delegate.openConsole = $0 })
    }.defaultSize(width: 760, height: 510)
  }
}
if CommandLine.arguments.contains("--version") {
  print("0.2.0")
  exit(0)
}
Desktop.main()
