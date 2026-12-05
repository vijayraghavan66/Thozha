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
            kotlin.setSrcDirs(listOf(companion.resolve("main/kotlin")))
            kotlin.include(
                "com/jarvis/companion/model/Models.kt",
                "com/jarvis/companion/model/GoalModels.kt",
                "com/jarvis/companion/data/GoalApiParser.kt",
                "com/jarvis/companion/data/ServerProfileRecords.kt",
                "com/jarvis/companion/fastpath/DevelopmentIntentClassifier.kt",
                "com/jarvis/companion/presentation/GoalFailurePresentation.kt",
            )
        }
        test {
            kotlin.setSrcDirs(listOf(companion.resolve("test/kotlin")))
            kotlin.include(
                "com/jarvis/companion/data/GoalApiParserTest.kt",
                "com/jarvis/companion/data/ServerProfileRecordsChecks.kt",
                "com/jarvis/companion/fastpath/DevelopmentScopeCheck.kt",
                "com/jarvis/companion/presentation/GoalFailurePresentationTest.kt",
            )
        }
    }
}

dependencies {
    implementation("org.json:json:20250517")
    testImplementation("junit:junit:4.13.2")
}

tasks.test { useJUnit() }

val checks = mapOf(
    "verifyServerProfiles" to "com.jarvis.companion.data.ServerProfileRecordsChecks",
    "verifyDevelopmentScope" to "com.jarvis.companion.fastpath.DevelopmentScopeCheckKt",
)
checks.forEach { (taskName, entry) ->
    val task = tasks.register<JavaExec>(taskName) {
        group = "verification"
        dependsOn(tasks.testClasses)
        classpath = sourceSets.test.get().runtimeClasspath
        mainClass.set(entry)
    }
    tasks.check { dependsOn(task) }
}
