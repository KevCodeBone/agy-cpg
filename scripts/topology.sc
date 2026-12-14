@main def main(): Unit = {
  val internalMethods = cpg.method.isExternal(false).l.filterNot { m =>
    m.name.startsWith("<operator>") ||
    m.name.startsWith("<init>") ||
    m.name.contains("<clinit>") ||
    m.name.startsWith("<global>") ||
    m.name.matches(".*\\.(go|py|js|ts|tsx|jsx|rb|php)$")
  }

  val nonTestMethods = internalMethods.filterNot { m =>
    val f = m.filename.toLowerCase
    f.contains("_test.") || f.contains("/test") || f.contains("/tests/") || f.endsWith(".spec.ts") || f.endsWith(".test.ts") || f.endsWith(".test.js")
  }

  val workingMethods = if (nonTestMethods.nonEmpty) nonTestMethods else internalMethods
  val internalNames = workingMethods.map(_.fullName).toSet

  val allFiles = cpg.file.l.filterNot(_.name == "<unknown>")
  val nonTestFiles = allFiles.filterNot { f =>
    val n = f.name.toLowerCase
    n.contains("_test.") || n.contains("/test") || n.contains("/tests/")
  }

  // Shard 1: repo_overview
  println("<<<SHARD:repo_overview:Codebase Overview & Metrics:0.10>>>")
  println(s"| metric | value |")
  println(s"|---|---|")
  println(s"| total_files | ${allFiles.size} (${nonTestFiles.size} non-test) |")
  println(s"| internal_methods | ${internalMethods.size} (${workingMethods.size} non-test) |")
  println(s"| external_symbols | ${cpg.method.isExternal(true).size} |")
  println(s"| type_declarations | ${cpg.typeDecl.isExternal(false).size} |")
  println(s"| call_sites | ${cpg.call.size} |")
  println("<<<END_SHARD>>>")

  // Shard 2: packages_modules
  println("<<<SHARD:packages_modules:Packages & Directory Topology:0.15>>>")
  val dirStats = workingMethods.groupBy { m =>
    val idx = m.filename.lastIndexOf('/')
    if (idx > 0) m.filename.substring(0, idx) else "."
  }.toList.sortBy { case (dir, ms) => (-ms.size, dir) }

  println("| package_dir | files | methods | sample_symbols |")
  println("|---|---|---|---|")
  dirStats.foreach { case (dir, ms) =>
    val fileCount = ms.map(_.filename).distinct.size
    val samples = ms.map(_.name).distinct.take(5).mkString(", ")
    println(s"| `$dir` | $fileCount | ${ms.size} | $samples |")
  }
  println("<<<END_SHARD>>>")

  // Shard 3: api_and_entrypoints
  println("<<<SHARD:api_and_entrypoints:Entry Points & API Handlers:0.25>>>")
  val handlerPattern = "(?i)(main|servehttp|handler|handle|route|router|endpoint|webhook|controller|listen|server|process|intake|verify|run|exec|cmd|start|api|post|get|put|delete|patch|dispatch)"
  val entryMethods = workingMethods.filter { m =>
    val nameMatches = m.name.matches(".*" + handlerPattern + ".*")
    val hasHttpParams = m.parameter.typeFullName.exists { t =>
      val tl = t.toLowerCase
      tl.contains("http.") || tl.contains("request") || tl.contains("response") || tl.contains("context") || tl.contains("gin.") || tl.contains("echo.") || tl.contains("fiber.") || tl.contains("fastapi") || tl.contains("express")
    }
    val hasNoInternalCallers = m.caller.isExternal(false).filter(c => internalNames.contains(c.fullName) && c.fullName != m.fullName).isEmpty
    nameMatches || hasHttpParams || (hasNoInternalCallers && !m.name.startsWith("New") && !m.name.startsWith("init"))
  }.sortBy { m =>
    val calleeCount = m.callee.isExternal(false).size
    (-calleeCount, m.filename, m.lineNumber.getOrElse(0))
  }

  val routeCalls = cpg.call.name("(?i)(Handle|HandleFunc|Get|Post|Put|Delete|Patch|Route|Use|Listen|ListenAndServe|Group|Mount).*").l.filterNot { c =>
    val f = c.file.name.headOption.getOrElse("").toLowerCase
    f.contains("_test.")
  }.take(40)

  if (routeCalls.nonEmpty) {
    println("Route / Server Registrations:")
    routeCalls.foreach { c =>
      val fname = c.file.name.headOption.getOrElse("?")
      val ln = c.lineNumber.getOrElse(0)
      val code = c.code.replace("\n", " ").replace("|", "/").take(110)
      println(s"- `$fname:$ln` `${c.name}` -> `$code`")
    }
  }

  println("Handler & Entry Symbols:")
  println("| symbol | location | signature | callees |")
  println("|---|---|---|---|")
  entryMethods.take(60).foreach { m =>
    val ln = m.lineNumber.getOrElse(0)
    val sig = m.signature.replace("|", "/").take(70)
    val callees = m.callee.isExternal(false).name.filterNot(_.startsWith("<")).distinct.take(5).mkString(", ")
    println(s"| `${m.fullName}` | `${m.filename}:$ln` | `$sig` | $callees |")
  }
  println("<<<END_SHARD>>>")

  // Shard 4: hot_paths
  println("<<<SHARD:hot_paths:Hot Paths & Call Graph Centrality:0.25>>>")
  val rankedHot = workingMethods.map { m =>
    val callers = m.caller.isExternal(false).l.filter(c => internalNames.contains(c.fullName) && c.fullName != m.fullName).distinctBy(_.fullName)
    val internalCallees = m.callee.isExternal(false).l.filter(c => internalNames.contains(c.fullName) && c.fullName != m.fullName).distinctBy(_.fullName)
    val externalCalls = m.callee.isExternal(true).name.filterNot(_.startsWith("<")).distinct.l
    val score = callers.size * 2 + internalCallees.size * 2 + externalCalls.size
    (m, score, callers, internalCallees, externalCalls)
  }.sortBy { case (m, score, _, _, _) => (-score, m.filename) }

  println("| method | location | fan_in | fan_out | primary_call_chain |")
  println("|---|---|---|---|---|")
  rankedHot.take(45).foreach { case (m, _, callers, callees, extCalls) =>
    val ln = m.lineNumber.getOrElse(0)
    val callerSummary = if (callers.nonEmpty) callers.map(_.name).take(3).mkString(",") else "root"
    val calleeSummary = if (callees.nonEmpty) callees.map(_.name).take(4).mkString(",") else extCalls.take(3).mkString(",")
    println(s"| `${m.name}` | `${m.filename}:$ln` | ${callers.size} | ${callees.size} | $callerSummary -> `${m.name}` -> $calleeSummary |")
  }
  println("<<<END_SHARD>>>")

  // Shard 5: stores_and_types
  println("<<<SHARD:stores_and_types:Data Models, Stores & External Sinks:0.15>>>")
  val typeDecls = cpg.typeDecl.isExternal(false).l.filterNot { td =>
    td.name.startsWith("<") || td.filename.toLowerCase.contains("_test.")
  }.sortBy { td => (-td.member.size, td.filename, td.name) }

  println("Core Types & Models:")
  println("| type | location | fields | methods |")
  println("|---|---|---|---|")
  typeDecls.take(45).foreach { td =>
    val ln = td.lineNumber.getOrElse(0)
    val members = td.member.name.l.take(6).mkString(", ")
    val methods = td.method.name.filterNot(_.startsWith("<")).l.take(5).mkString(", ")
    println(s"| `${td.name}` | `${td.filename}:$ln` | $members | $methods |")
  }

  val sinkCalls = cpg.call.l.filter { c =>
    val f = c.file.name.headOption.getOrElse("").toLowerCase
    val mfn = c.methodFullName.toLowerCase
    val cn = c.name.toLowerCase
    !f.contains("_test.") && (
      mfn.contains("sql") || mfn.contains("pgx") || mfn.contains("db") ||
      mfn.contains("http") || mfn.contains("grpc") || mfn.contains("redis") ||
      mfn.contains("kafka") || mfn.contains("pubsub") ||
      cn.matches(".*(query|exec|insert|update|delete|commit|rollback|begin|publish|consume|listen|fetch|verify|dial|open).*")
    )
  }.take(40)

  if (sinkCalls.nonEmpty) {
    println("Persistence & External I/O Sinks:")
    sinkCalls.foreach { c =>
      val fname = c.file.name.headOption.getOrElse("?")
      val ln = c.lineNumber.getOrElse(0)
      val callerName = c.method.name
      val target = if (c.methodFullName.nonEmpty && !c.methodFullName.startsWith("<")) c.methodFullName else c.name
      println(s"- `$fname:$ln` in `$callerName` -> `$target`")
    }
  }
  println("<<<END_SHARD>>>")

  // Shard 6: integration_map
  println("<<<SHARD:integration_map:Extension Points vs New Implementation Map:0.10>>>")
  val interfacesOrRouters = typeDecls.filter { td =>
    td.method.nonEmpty || td.name.matches("(?i).*(Handler|Processor|Store|Client|Service|Config|Server|Repo|Provider|Registry|Verifier|Metrics).*")
  }.take(30)
  println("Existing Reusable Components (integrate here before adding parallel paths):")
  interfacesOrRouters.foreach { td =>
    val ln = td.lineNumber.getOrElse(0)
    val meths = td.method.name.filterNot(_.startsWith("<")).l.take(6).mkString(", ")
    println(s"- `${td.name}` (`${td.filename}:$ln`): methods=[$meths]")
  }
  println("<<<END_SHARD>>>")
}
