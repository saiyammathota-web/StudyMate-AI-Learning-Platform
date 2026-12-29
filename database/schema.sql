-- =====================================================================
-- StudyMate – AI-Powered Smart Learning Platform
-- MySQL Database Schema
-- Target: MySQL 8.0+ / MariaDB 10.4+ (InnoDB, utf8mb4)
--
-- Required core tables (13):
--   users, documents, document_chunks, chat_sessions, chat_messages,
--   generated_notes, generated_questions, quizzes, quiz_questions,
--   quiz_attempts, study_tasks, notifications, admin_logs
-- Supporting tables:
--   password_resets, user_settings, subjects, study_sessions,
--   announcements, activity_logs
-- =====================================================================

CREATE DATABASE IF NOT EXISTS `studymate_db`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

USE `studymate_db`;

SET FOREIGN_KEY_CHECKS = 0;
DROP TABLE IF EXISTS
  `admin_logs`, `notifications`, `study_tasks`, `quiz_attempts`,
  `quiz_questions`, `quizzes`, `generated_questions`, `generated_notes`,
  `chat_messages`, `chat_sessions`, `document_chunks`, `documents`,
  `password_resets`, `user_settings`, `subjects`, `study_sessions`,
  `announcements`, `activity_logs`, `users`;
SET FOREIGN_KEY_CHECKS = 1;

-- ---------------------------------------------------------------------
-- 1. Users
-- ---------------------------------------------------------------------
CREATE TABLE `users` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `full_name` VARCHAR(120) NOT NULL,
  `username` VARCHAR(50) NOT NULL,
  `email` VARCHAR(150) NOT NULL,
  `password_hash` VARCHAR(255) NOT NULL,
  `role` ENUM('student','admin') NOT NULL DEFAULT 'student',
  `is_active` TINYINT(1) NOT NULL DEFAULT 1,
  `email_verified` TINYINT(1) NOT NULL DEFAULT 0,
  `avatar_filename` VARCHAR(255) DEFAULT NULL,
  `phone` VARCHAR(30) DEFAULT NULL,
  `college` VARCHAR(180) DEFAULT NULL,
  `course` VARCHAR(120) DEFAULT NULL,
  `semester` VARCHAR(30) DEFAULT NULL,
  `bio` TEXT DEFAULT NULL,
  `session_version` INT NOT NULL DEFAULT 1,
  `last_login_at` DATETIME DEFAULT NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_users_username` (`username`),
  UNIQUE KEY `uq_users_email` (`email`),
  KEY `idx_users_role_active` (`role`, `is_active`),
  KEY `idx_users_created_at` (`created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
-- Password reset OTP codes (supporting table for authentication)
-- ---------------------------------------------------------------------
CREATE TABLE `password_resets` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `user_id` INT UNSIGNED NOT NULL,
  `otp_hash` CHAR(64) NOT NULL,
  `expires_at` DATETIME NOT NULL,
  `attempts` INT UNSIGNED NOT NULL DEFAULT 0,
  `max_attempts` INT UNSIGNED NOT NULL DEFAULT 5,
  `used` TINYINT(1) NOT NULL DEFAULT 0,
  `verified` TINYINT(1) NOT NULL DEFAULT 0,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_pr_user_created` (`user_id`, `created_at`),
  KEY `idx_pr_expires` (`expires_at`),
  CONSTRAINT `fk_pr_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
-- User preferences / settings (supporting table)
-- ---------------------------------------------------------------------
CREATE TABLE `user_settings` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `user_id` INT UNSIGNED NOT NULL,
  `theme` ENUM('light','dark','system') NOT NULL DEFAULT 'light',
  `daily_goal_minutes` INT NOT NULL DEFAULT 120,
  `daily_task_goal` INT NOT NULL DEFAULT 3,
  `default_quiz_questions` INT NOT NULL DEFAULT 5,
  `default_notes_type` ENUM('short','detailed','topic_wise','definitions','key_points','exam_prep') NOT NULL DEFAULT 'short',
  `email_notifications` TINYINT(1) NOT NULL DEFAULT 1,
  `study_reminders` TINYINT(1) NOT NULL DEFAULT 1,
  `reminder_time` TIME DEFAULT '18:00:00',
  `weekly_summary` TINYINT(1) NOT NULL DEFAULT 1,
  `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_user_settings_user` (`user_id`),
  CONSTRAINT `fk_settings_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
-- 2. Documents
-- ---------------------------------------------------------------------
CREATE TABLE `documents` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `user_id` INT UNSIGNED NOT NULL,
  `title` VARCHAR(200) NOT NULL,
  `original_filename` VARCHAR(255) NOT NULL,
  `stored_filename` VARCHAR(255) NOT NULL,
  `file_path` VARCHAR(500) NOT NULL,
  `file_size` BIGINT UNSIGNED NOT NULL DEFAULT 0,
  `page_count` INT UNSIGNED NOT NULL DEFAULT 0,
  `word_count` INT UNSIGNED NOT NULL DEFAULT 0,
  `subject` VARCHAR(120) NOT NULL DEFAULT 'General',
  `description` TEXT DEFAULT NULL,
  `extracted_text` LONGTEXT DEFAULT NULL,
  `processing_status` ENUM('processing','ready','failed') NOT NULL DEFAULT 'ready',
  `uploaded_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `last_accessed_at` DATETIME DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_docs_user_subject` (`user_id`, `subject`),
  KEY `idx_docs_user_uploaded` (`user_id`, `uploaded_at`),
  KEY `idx_docs_subject` (`subject`),
  CONSTRAINT `fk_docs_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
-- 3. Document Chunks
-- ---------------------------------------------------------------------
CREATE TABLE `document_chunks` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `document_id` INT UNSIGNED NOT NULL,
  `chunk_index` INT NOT NULL,
  `page_number` INT UNSIGNED NOT NULL,
  `content` TEXT NOT NULL,
  `char_count` INT UNSIGNED NOT NULL DEFAULT 0,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_chunk_doc_index` (`document_id`, `chunk_index`),
  KEY `idx_chunk_doc_page` (`document_id`, `page_number`),
  CONSTRAINT `fk_chunk_doc` FOREIGN KEY (`document_id`) REFERENCES `documents` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
-- 4. Chat Sessions
--    document_id IS NULL means the chat is scoped to a subject (or all PDFs)
-- ---------------------------------------------------------------------
CREATE TABLE `chat_sessions` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `user_id` INT UNSIGNED NOT NULL,
  `document_id` INT UNSIGNED DEFAULT NULL,
  `title` VARCHAR(200) NOT NULL DEFAULT 'New Chat',
  `subject` VARCHAR(120) DEFAULT NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_cs_user_updated` (`user_id`, `updated_at`),
  KEY `idx_cs_document` (`document_id`),
  CONSTRAINT `fk_cs_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_cs_document` FOREIGN KEY (`document_id`) REFERENCES `documents` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
-- 5. Chat Messages
-- ---------------------------------------------------------------------
CREATE TABLE `chat_messages` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `session_id` INT UNSIGNED NOT NULL,
  `user_id` INT UNSIGNED NOT NULL,
  `role` ENUM('user','assistant') NOT NULL,
  `content` LONGTEXT NOT NULL,
  `sources` JSON DEFAULT NULL,
  `model_used` VARCHAR(80) DEFAULT NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_cm_session_created` (`session_id`, `created_at`, `id`),
  KEY `idx_cm_user_role_created` (`user_id`, `role`, `created_at`),
  CONSTRAINT `fk_cm_session` FOREIGN KEY (`session_id`) REFERENCES `chat_sessions` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_cm_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
-- 6. Generated Notes
-- ---------------------------------------------------------------------
CREATE TABLE `generated_notes` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `user_id` INT UNSIGNED NOT NULL,
  `document_id` INT UNSIGNED DEFAULT NULL,
  `title` VARCHAR(220) NOT NULL,
  `subject` VARCHAR(120) DEFAULT NULL,
  `topic` VARCHAR(220) DEFAULT NULL,
  `notes_type` ENUM('short','detailed','topic_wise','definitions','key_points','exam_prep') NOT NULL,
  `content` LONGTEXT NOT NULL,
  `model_used` VARCHAR(80) DEFAULT NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_notes_user_created` (`user_id`, `created_at`),
  KEY `idx_notes_user_type` (`user_id`, `notes_type`),
  KEY `idx_notes_document` (`document_id`),
  CONSTRAINT `fk_notes_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_notes_document` FOREIGN KEY (`document_id`) REFERENCES `documents` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
-- 7. Generated Questions
-- ---------------------------------------------------------------------
CREATE TABLE `generated_questions` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `user_id` INT UNSIGNED NOT NULL,
  `document_id` INT UNSIGNED DEFAULT NULL,
  `batch_id` CHAR(32) NOT NULL,
  `topic` VARCHAR(220) DEFAULT NULL,
  `question_type` ENUM('mcq','short_answer','long_answer','important_exam','true_false','fill_blanks') NOT NULL,
  `difficulty` ENUM('easy','medium','hard') NOT NULL DEFAULT 'medium',
  `question_text` TEXT NOT NULL,
  `options` JSON DEFAULT NULL,
  `answer` TEXT NOT NULL,
  `explanation` TEXT DEFAULT NULL,
  `marks` INT NOT NULL DEFAULT 1,
  `model_used` VARCHAR(80) DEFAULT NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_gq_user_created` (`user_id`, `created_at`),
  KEY `idx_gq_batch` (`batch_id`),
  KEY `idx_gq_type_diff` (`user_id`, `question_type`, `difficulty`),
  KEY `idx_gq_document` (`document_id`),
  CONSTRAINT `fk_gq_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_gq_document` FOREIGN KEY (`document_id`) REFERENCES `documents` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
-- 8. Quizzes
-- ---------------------------------------------------------------------
CREATE TABLE `quizzes` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `user_id` INT UNSIGNED NOT NULL,
  `document_id` INT UNSIGNED DEFAULT NULL,
  `title` VARCHAR(200) NOT NULL,
  `subject` VARCHAR(120) DEFAULT NULL,
  `topic` VARCHAR(200) DEFAULT NULL,
  `difficulty` ENUM('easy','medium','hard') NOT NULL DEFAULT 'medium',
  `total_questions` INT NOT NULL DEFAULT 5,
  `duration_minutes` INT NOT NULL DEFAULT 10,
  `pass_percentage` INT NOT NULL DEFAULT 60,
  `source` ENUM('ai','manual') NOT NULL DEFAULT 'ai',
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_quiz_user_created` (`user_id`, `created_at`),
  KEY `idx_quiz_document` (`document_id`),
  CONSTRAINT `fk_quiz_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_quiz_document` FOREIGN KEY (`document_id`) REFERENCES `documents` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
-- 9. Quiz Questions
-- ---------------------------------------------------------------------
CREATE TABLE `quiz_questions` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `quiz_id` INT UNSIGNED NOT NULL,
  `question_order` INT NOT NULL DEFAULT 1,
  `question_text` TEXT NOT NULL,
  `options` JSON NOT NULL,
  `correct_index` TINYINT UNSIGNED NOT NULL,
  `explanation` TEXT DEFAULT NULL,
  `marks` INT NOT NULL DEFAULT 1,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_qq_order` (`quiz_id`, `question_order`),
  KEY `idx_qq_quiz` (`quiz_id`),
  CONSTRAINT `fk_qq_quiz` FOREIGN KEY (`quiz_id`) REFERENCES `quizzes` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
-- 10. Quiz Attempts
-- ---------------------------------------------------------------------
CREATE TABLE `quiz_attempts` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `quiz_id` INT UNSIGNED NOT NULL,
  `user_id` INT UNSIGNED NOT NULL,
  `status` ENUM('in_progress','submitted','auto_submitted') NOT NULL DEFAULT 'in_progress',
  `answers` JSON DEFAULT NULL,
  `correct_count` INT NOT NULL DEFAULT 0,
  `total_questions` INT NOT NULL DEFAULT 0,
  `score` DECIMAL(6,2) NOT NULL DEFAULT 0.00,
  `max_score` DECIMAL(6,2) NOT NULL DEFAULT 0.00,
  `percentage` DECIMAL(5,2) NOT NULL DEFAULT 0.00,
  `passed` TINYINT(1) NOT NULL DEFAULT 0,
  `time_taken_seconds` INT UNSIGNED NOT NULL DEFAULT 0,
  `started_at` DATETIME NOT NULL,
  `submitted_at` DATETIME DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_qa_user_submitted` (`user_id`, `submitted_at`),
  KEY `idx_qa_quiz_status` (`quiz_id`, `status`),
  KEY `idx_qa_user_status` (`user_id`, `status`),
  CONSTRAINT `fk_qa_quiz` FOREIGN KEY (`quiz_id`) REFERENCES `quizzes` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_qa_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
-- Subjects (supporting table for planner & exam dates)
-- ---------------------------------------------------------------------
CREATE TABLE `subjects` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `user_id` INT UNSIGNED NOT NULL,
  `name` VARCHAR(120) NOT NULL,
  `color` VARCHAR(20) NOT NULL DEFAULT '#6366f1',
  `exam_date` DATE DEFAULT NULL,
  `target_hours` DECIMAL(6,1) NOT NULL DEFAULT 0.0,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_subjects_user_name` (`user_id`, `name`),
  KEY `idx_subjects_exam` (`user_id`, `exam_date`),
  CONSTRAINT `fk_subjects_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
-- 11. Study Tasks
-- ---------------------------------------------------------------------
CREATE TABLE `study_tasks` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `user_id` INT UNSIGNED NOT NULL,
  `subject_id` INT UNSIGNED DEFAULT NULL,
  `title` VARCHAR(200) NOT NULL,
  `description` TEXT DEFAULT NULL,
  `task_type` ENUM('study','daily_goal','exam_prep','revision','assignment') NOT NULL DEFAULT 'study',
  `priority` ENUM('low','medium','high') NOT NULL DEFAULT 'medium',
  `due_date` DATE NOT NULL,
  `due_time` TIME DEFAULT NULL,
  `estimated_minutes` INT NOT NULL DEFAULT 60,
  `status` ENUM('pending','in_progress','completed') NOT NULL DEFAULT 'pending',
  `completed_at` DATETIME DEFAULT NULL,
  `reminder_sent_at` DATETIME DEFAULT NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_tasks_user_status_due` (`user_id`, `status`, `due_date`),
  KEY `idx_tasks_user_due` (`user_id`, `due_date`),
  KEY `idx_tasks_subject` (`subject_id`),
  CONSTRAINT `fk_tasks_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_tasks_subject` FOREIGN KEY (`subject_id`) REFERENCES `subjects` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
-- Study Sessions (supporting table: tracks study time for progress charts)
-- ---------------------------------------------------------------------
CREATE TABLE `study_sessions` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `user_id` INT UNSIGNED NOT NULL,
  `document_id` INT UNSIGNED DEFAULT NULL,
  `activity_type` ENUM('reading','chat','quiz','notes','planner','manual') NOT NULL DEFAULT 'manual',
  `duration_seconds` INT UNSIGNED NOT NULL DEFAULT 0,
  `activity_date` DATE NOT NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_ss_user_date` (`user_id`, `activity_date`),
  KEY `idx_ss_document` (`document_id`),
  CONSTRAINT `fk_ss_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_ss_document` FOREIGN KEY (`document_id`) REFERENCES `documents` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
-- 12. Notifications
-- ---------------------------------------------------------------------
CREATE TABLE `notifications` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `user_id` INT UNSIGNED NOT NULL,
  `title` VARCHAR(200) NOT NULL,
  `message` TEXT NOT NULL,
  `type` ENUM('info','reminder','exam','quiz','system','success') NOT NULL DEFAULT 'info',
  `link_url` VARCHAR(300) DEFAULT NULL,
  `is_read` TINYINT(1) NOT NULL DEFAULT 0,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_notif_user_read_created` (`user_id`, `is_read`, `created_at`),
  CONSTRAINT `fk_notif_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
-- Platform Announcements (admin-managed content)
-- ---------------------------------------------------------------------
CREATE TABLE `announcements` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `admin_id` INT UNSIGNED DEFAULT NULL,
  `title` VARCHAR(200) NOT NULL,
  `body` TEXT NOT NULL,
  `audience` ENUM('all','students') NOT NULL DEFAULT 'all',
  `is_published` TINYINT(1) NOT NULL DEFAULT 1,
  `published_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_ann_published` (`is_published`, `published_at`),
  CONSTRAINT `fk_ann_admin` FOREIGN KEY (`admin_id`) REFERENCES `users` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
-- User Activity Logs (recent activities feed & website activity monitor)
-- ---------------------------------------------------------------------
CREATE TABLE `activity_logs` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `user_id` INT UNSIGNED DEFAULT NULL,
  `action_type` VARCHAR(60) NOT NULL,
  `description` VARCHAR(300) NOT NULL,
  `ip_address` VARCHAR(45) DEFAULT NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_al_user_created` (`user_id`, `created_at`),
  KEY `idx_al_action_created` (`action_type`, `created_at`),
  KEY `idx_al_created` (`created_at`),
  CONSTRAINT `fk_al_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------
-- 13. Admin Logs (audit trail of administrative actions)
-- ---------------------------------------------------------------------
CREATE TABLE `admin_logs` (
  `id` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `admin_id` INT UNSIGNED DEFAULT NULL,
  `action` VARCHAR(100) NOT NULL,
  `target_type` VARCHAR(50) DEFAULT NULL,
  `target_id` VARCHAR(64) DEFAULT NULL,
  `details` TEXT DEFAULT NULL,
  `ip_address` VARCHAR(45) DEFAULT NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_admin_logs_admin_created` (`admin_id`, `created_at`),
  KEY `idx_admin_logs_action` (`action`),
  KEY `idx_admin_logs_created` (`created_at`),
  CONSTRAINT `fk_admin_logs_admin` FOREIGN KEY (`admin_id`) REFERENCES `users` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
