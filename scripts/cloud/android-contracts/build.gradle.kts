plugins {
    kotlin("jvm") version "2.2.21"
}

// Compile real source files in place. No copied implementation, Android stubs,
// simulated approval tap, TDLib placeholder, or APK packaging task is involved.
val companion = rootDir.resolve("../../../android-companion/app/src")
kotlin {
    jvmToolchain(17)
    sourceSets {
        main {
            kotlin.setSrcDirs(listOf(companion.resolve("main/kotlin"), rootDir.resolve("../../../jarvis-link/companion/src/main/kotlin")))
            kotlin.include(
                "com/jarvis/companion/model/Models.kt",
                "com/jarvis/companion/model/GoalModels.kt",
                "com/jarvis/companion/data/GoalApiParser.kt",
                "com/jarvis/companion/data/ServerProfileRecords.kt",
                "com/jarvis/companion/fastpath/DevelopmentIntentClassifier.kt",
                "com/jarvis/companion/presentation/GoalFailurePresentation.kt",
                "com/jarvis/companion/link/TaskNotificationPolicy.kt",
                "com/jarvis/companion/link/NotificationPolicy.kt",
                "com/jarvis/companion/revenue/RevenueModels.kt",
                "com/jarvis/companion/revenue/RevenueProfileValue.kt",
                "com/jarvis/companion/revenue/RevenuePresentation.kt",
                "com/jarvis/companion/revenue/RevenueNotificationPolicy.kt",
                "com/jarvis/companion/revenue/ApprovalHistoryBinding.kt",
                "com/jarvis/companion/presentation/PresentationModels.kt",
                "com/jarvis/companion/presentation/ApprovalDecisionPresentation.kt",
                "com/jarvis/companion/presentation/TaskPresentation.kt",
                "com/jarvis/link/**",
            )
        }
        test {
            kotlin.setSrcDirs(listOf(companion.resolve("test/kotlin"), rootDir.resolve("../../../jarvis-link/companion/src/test/kotlin")))
            kotlin.include(
                "com/jarvis/companion/data/GoalApiParserTest.kt",
                "com/jarvis/companion/data/ServerProfileRecordsChecks.kt",
                "com/jarvis/companion/fastpath/DevelopmentScopeCheck.kt",
                "com/jarvis/companion/presentation/GoalFailurePresentationTest.kt",
                "com/jarvis/companion/link/TaskNotificationChecks.kt",
                "com/jarvis/companion/link/NotificationPolicyTest.kt",
                "com/jarvis/companion/revenue/*Test.kt",
                "com/jarvis/link/CompanionProtocolTest.kt",
            )
        }
    }
}

dependencies {
    implementation("org.json:json:20250517")
    testImplementation("junit:junit:4.13.2")
}

tasks.test {
    useJUnit()
    systemProperty("thozha.revenue.fixture", rootDir.resolve("../../../docs/evidence/revenue-review-protocol.json").absolutePath)
}

val checks = mapOf(
    "verifyServerProfiles" to "com.jarvis.companion.data.ServerProfileRecordsChecks",
    "verifyDevelopmentScope" to "com.jarvis.companion.fastpath.DevelopmentScopeCheckKt",
    "verifyTaskNotifications" to "com.jarvis.companion.link.TaskNotificationChecksKt",
    "verifyLinkProtocol" to "com.jarvis.link.CompanionProtocolTest",
)
checks.forEach { (taskName, entry) ->
    val task = tasks.register<JavaExec>(taskName) {
        group = "verification"
        dependsOn(tasks.testClasses)
        classpath = sourceSets.test.get().runtimeClasspath
        mainClass.set(entry)
        if (taskName == "verifyLinkProtocol") args(rootDir.resolve("../../../jarvis-link/fixtures/envelope-v1.test.json").absolutePath)
    }
    tasks.check { dependsOn(task) }
}
